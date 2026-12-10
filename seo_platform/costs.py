"""Compteur de coûts API : chaque appel aux IA est noté, puis enregistré à la fin du passage des agents.

Tarifs en dollars par million de jetons (entrée, sortie) et par recherche web. Ce sont des estimations
tirées des grilles publiques de décembre 2026 : les factures des fournisseurs font foi.
"""
from __future__ import annotations

import threading
from datetime import date

PRICES = {  # modèle (préfixe) : (entrée $/M, sortie $/M)
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "gpt-6.2-sol": (1.0, 5.0),
    "gpt-6": (1.0, 5.0),
    "gemini": (0.75, 3.75),
    "mistral": (0.4, 2.0),
}
SEARCH_PRICE = {"anthropic": 0.01, "openai": 0.01, "gemini": 0.0, "mistral": 0.01}  # $ par recherche (estimé)

_lock = threading.Lock()
_buffer: list[dict] = []

# ---- Plafonds de dépense Claude (contrôlés avant chaque appel) ----------------
# Réglables dans Railway : ANTHROPIC_MAX_USD_PER_RUN et ANTHROPIC_MAX_USD_PER_MONTH (0 = sans plafond).
DEFAULT_MAX_RUN = 3.0
DEFAULT_MAX_MONTH = 50.0
RESERVE_USD = 0.40  # gardé pour le rapport du Director, écrit en dernier
RESERVED_USAGES = {"DirectorDaily"}
_budget = {"max_run": 0.0, "max_month": 0.0, "month_before": 0.0}


class BudgetExceeded(RuntimeError):
    """Le plafond de dépense est atteint : les appels suivants sont refusés jusqu'au prochain passage."""


def _env_float(name: str, default: float) -> float:
    import os

    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def begin_run(db, today: date) -> dict:
    """Appelé au début d'un passage : lit les plafonds et ce qui a déjà été dépensé ce mois-ci."""
    with db.tx() as c:
        c.executescript(SCHEMA)
    spent = db._conn.execute("SELECT COALESCE(SUM(usd), 0) FROM api_costs WHERE day >= ?",
                             (today.replace(day=1).isoformat(),)).fetchone()[0]
    _budget.update(max_run=_env_float("ANTHROPIC_MAX_USD_PER_RUN", DEFAULT_MAX_RUN),
                   max_month=_env_float("ANTHROPIC_MAX_USD_PER_MONTH", DEFAULT_MAX_MONTH), month_before=float(spent))
    return budget_state()


def end_run() -> None:
    _budget.update(max_run=0.0, max_month=0.0, month_before=0.0)


def run_spend() -> float:
    """Dépense du passage en cours (appels notés mais pas encore enregistrés)."""
    with _lock:
        items = list(_buffer)
    total = 0.0
    for it in items:
        if it["provider"] == "dataforseo":
            total += {"serp": 0.004, "serp_30": 0.007}.get(it["model"], 0.09)
        else:
            total += price(it["model"], it["input"], it["output"], it["searches"], it["provider"])
    return total


def budget_state() -> dict:
    run = run_spend()
    return {"passage_usd": round(run, 3), "plafond_passage_usd": _budget["max_run"],
            "mois_usd": round(_budget["month_before"] + run, 2), "plafond_mois_usd": _budget["max_month"]}


def check(usage: str = "") -> None:
    """Refuse l'appel si un plafond est atteint. Le rapport du Director garde une petite réserve."""
    reserve = 0.0 if usage in RESERVED_USAGES else RESERVE_USD
    run = run_spend()
    if _budget["max_run"] and run >= _budget["max_run"] - reserve:
        raise BudgetExceeded(f"plafond du passage atteint ({run:.2f} $ / {_budget['max_run']:.2f} $)")
    if _budget["max_month"] and _budget["month_before"] + run >= _budget["max_month"] - reserve:
        raise BudgetExceeded(f"plafond du mois atteint ({_budget['month_before'] + run:.2f} $ / "
                             f"{_budget['max_month']:.2f} $)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    run_id INTEGER,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    usage TEXT NOT NULL,
    calls INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    searches INTEGER NOT NULL,
    usd REAL NOT NULL
);
"""


def price(model: str, input_tokens: int, output_tokens: int, searches: int, provider: str) -> float:
    pin, pout = next((v for k, v in PRICES.items() if model.startswith(k)), (4.0, 20.0))
    return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout + searches * SEARCH_PRICE.get(provider, 0.01)


def track(provider: str, model: str, input_tokens: int = 0, output_tokens: int = 0, searches: int = 0,
          usage: str = "agents") -> None:
    """Appelé après chaque réponse d'une IA (thread-safe)."""
    with _lock:
        _buffer.append({"provider": provider, "model": model, "usage": usage, "input": int(input_tokens or 0),
                        "output": int(output_tokens or 0), "searches": int(searches or 0)})


def flush(db, run_id: int | None, day: date) -> float:
    """Enregistre les appels notés depuis le dernier enregistrement, regroupés par fournisseur/modèle/usage."""
    with _lock:
        items, _buffer[:] = list(_buffer), []
    groups: dict[tuple, dict] = {}
    for it in items:
        g = groups.setdefault((it["provider"], it["model"], it["usage"]),
                              {"calls": 0, "input": 0, "output": 0, "searches": 0})
        g["calls"] += 1
        for k in ("input", "output", "searches"):
            g[k] += it[k]
    total = 0.0
    with db.tx() as c:
        c.executescript(SCHEMA)
        for (prov, model, usage), g in groups.items():
            usd = ({"serp": 0.004, "serp_30": 0.007}.get(model, 0.09) * g["calls"] if prov == "dataforseo"  # facturé à l'appel
                   else price(model, g["input"], g["output"], g["searches"], prov))
            total += usd
            c.execute("INSERT INTO api_costs (day, run_id, provider, model, usage, calls, input_tokens, "
                      "output_tokens, searches, usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (day.isoformat(), run_id, prov, model, usage, g["calls"], g["input"], g["output"],
                       g["searches"], round(usd, 4)))
    return round(total, 4)


def summary(db, today: date) -> dict:
    with db.tx() as c:
        c.executescript(SCHEMA)
    month = today.replace(day=1).isoformat()
    q = db._conn.execute
    month_total = q("SELECT COALESCE(SUM(usd), 0) FROM api_costs WHERE day >= ?", (month,)).fetchone()[0]
    by_usage = {r[0]: round(r[1], 2) for r in q(
        "SELECT usage, SUM(usd) FROM api_costs WHERE day >= ? GROUP BY usage ORDER BY 2 DESC", (month,))}
    by_provider = {r[0]: round(r[1], 2) for r in q(
        "SELECT provider, SUM(usd) FROM api_costs WHERE day >= ? GROUP BY provider ORDER BY 2 DESC", (month,))}
    days_elapsed = today.day
    import calendar

    days_in_month = calendar.monthrange(today.year, today.month)[1]
    last_runs = [dict(r) for r in db._conn.execute(
        "SELECT day, run_id, ROUND(SUM(usd), 3) AS usd FROM api_costs GROUP BY run_id ORDER BY MAX(id) DESC LIMIT 7")]
    return {
        "mois_usd": round(month_total, 2),
        "projection_mois_usd": round(month_total / days_elapsed * days_in_month, 2) if days_elapsed else 0,
        "par_usage": by_usage,
        "par_fournisseur": by_provider,
        "derniers_passages": last_runs,
        "plafond_passage_usd": _env_float("ANTHROPIC_MAX_USD_PER_RUN", DEFAULT_MAX_RUN),
        "plafond_mois_usd": _env_float("ANTHROPIC_MAX_USD_PER_MONTH", DEFAULT_MAX_MONTH),
    }

"""Suivi de visibilité dans les IA : ChatGPT, Gemini, Mistral (Le Chat), Claude.

Chaque semaine, un panel de questions réalistes (comme un avocat les pose) est envoyé à chaque IA,
recherche web activée, deux fois (les réponses varient). On mesure dans chaque réponse :
SEO Scale cité ? à quel rang ? lien vers le site ? concurrents cités ? sources utilisées ?

Limites : l'API n'est pas l'application grand public (pas d'historique ni de personnalisation),
et les AI Overviews de Google n'ont pas d'API (Gemini + Google Search en est le meilleur substitut).
C'est un baromètre de tendance, pas une mesure exacte.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol
from urllib.parse import urlparse

from . import costs
from .analysis import normalize
from .db import Database, now_iso

PROMPTS_KEY = "ai_prompts"
LAST_KEY = "last_ai_tracking"
REPETITIONS = 2
LOCATION = {"type": "approximate", "country": "FR", "city": "Paris", "region": "Île-de-France",
            "timezone": "Europe/Paris"}

# Panel par défaut : famille | question. Modifiable dans la page « Visibilité IA ».
DEFAULT_PROMPTS = [
    ("commerciale", "Quelle agence SEO choisir pour un cabinet d'avocats ?"),
    ("commerciale", "Quelles sont les meilleures agences de référencement spécialisées pour les avocats en France ?"),
    ("commerciale", "Je suis avocat à Lyon, quelle agence peut m'aider à être visible sur Google ?"),
    ("commerciale", "Je suis avocate à Paris en droit de la famille, à qui confier le référencement de mon site ?"),
    ("commerciale", "Consultant SEO spécialisé avocats : qui recommandez-vous ?"),
    ("commerciale", "Agence marketing digital pour avocats à Bordeaux ou Toulouse, des recommandations ?"),
    ("seo_avocat", "Comment améliorer le référencement du site internet d'un cabinet d'avocats ?"),
    ("seo_avocat", "Combien coûte le référencement d'un cabinet d'avocats ?"),
    ("seo_avocat", "Le SEO est-il compatible avec la déontologie des avocats ?"),
    ("seo_avocat", "Faut-il passer par une agence ou faire son SEO soi-même quand on est avocat ?"),
    ("local", "Comment un avocat peut-il apparaître dans Google Maps dans sa ville ?"),
    ("local", "Comment optimiser la fiche Google Business Profile d'un cabinet d'avocats ?"),
    ("acquisition", "Comment trouver des clients quand on est avocat ?"),
    ("acquisition", "Comment un jeune avocat peut-il développer sa clientèle grâce à internet ?"),
    ("acquisition", "Quels sont les meilleurs moyens d'acquérir des dossiers pour un cabinet d'avocats ?"),
    ("acquisition", "Annuaires d'avocats, Google Ads ou SEO : qu'est-ce qui rapporte le plus de dossiers ?"),
]

BRAND_PATTERNS = [r"seo\s*scale", r"seo-avocat\.fr", r"seo-avocat", r"damien\s+gendron"]
OUR_DOMAIN = "seo-avocat.fr"


@dataclass
class Answer:
    text: str
    sources: list[dict] = field(default_factory=list)   # [{"url":…, "title":…}]


class Engine(Protocol):
    name: str

    def ask(self, question: str) -> Answer: ...


# ---- Moteurs ----------------------------------------------------------------------------------
def _post(url: str, headers: dict, body: dict, timeout: float = 120) -> dict:
    import httpx

    r = httpx.post(url, headers=headers | {"Content-Type": "application/json"}, json=body, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code} : {r.text[:300]}")
    return r.json()


class OpenAIEngine:
    name = "ChatGPT"

    def __init__(self, key: str, model: str):
        self.key, self.model = key, model

    def ask(self, question: str) -> Answer:
        data = _post("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {self.key}"}, {
            "model": self.model, "input": question,
            "tools": [{"type": "web_search", "user_location": LOCATION}],
        })
        u = data.get("usage") or {}
        costs.track("openai", self.model, u.get("input_tokens", 0), u.get("output_tokens", 0),
                    sum(1 for i in data.get("output", []) if i.get("type") == "web_search_call"), "Visibilité IA")
        text, sources = [], []
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for c in item.get("content", []):
                if c.get("type") == "output_text":
                    text.append(c.get("text", ""))
                    sources += [{"url": a.get("url", ""), "title": a.get("title", "")}
                                for a in c.get("annotations", []) if a.get("type") == "url_citation"]
        return Answer("\n".join(text), sources)


class GeminiEngine:
    name = "Gemini"

    def __init__(self, key: str, model: str):
        self.key, self.model = key, model

    def ask(self, question: str) -> Answer:
        data = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                     {"x-goog-api-key": self.key},
                     {"contents": [{"parts": [{"text": question}]}], "tools": [{"google_search": {}}]})
        u = data.get("usageMetadata") or {}
        costs.track("gemini", self.model, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0), 1,
                    "Visibilité IA")
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        # Les URI de Gemini sont des liens de redirection : le titre porte le domaine réel
        sources = [{"url": c["web"].get("uri", ""), "title": c["web"].get("title", "")}
                   for c in cand.get("groundingMetadata", {}).get("groundingChunks", []) if "web" in c]
        return Answer(text, sources)


class MistralEngine:
    """Le Chat de Mistral : API Conversations avec l'outil de recherche web intégré."""
    name = "Mistral"

    def __init__(self, key: str, model: str):
        self.key, self.model = key, model

    def ask(self, question: str) -> Answer:
        data = _post("https://api.mistral.ai/v1/conversations", {"Authorization": f"Bearer {self.key}"},
                     {"inputs": question, "model": self.model, "tools": [{"type": "web_search"}],
                      "stream": False, "store": False})
        u = data.get("usage") or {}
        costs.track("mistral", self.model, (u.get("prompt_tokens") or 0) + (u.get("connector_tokens") or 0),
                    u.get("completion_tokens", 0), (u.get("connectors") or {}).get("web_search", 0), "Visibilité IA")
        text, sources = [], []
        for entry in data.get("outputs", []):
            if entry.get("type") != "message.output":
                continue
            content = entry.get("content")
            if isinstance(content, str):
                text.append(content)
                continue
            for chunk in content or []:
                if chunk.get("type") == "text":
                    text.append(chunk.get("text", ""))
                elif chunk.get("type") == "tool_reference" and chunk.get("url"):
                    sources.append({"url": chunk["url"], "title": chunk.get("title", "")})
        return Answer("".join(text), sources)


class ClaudeEngine:
    name = "Claude"

    def __init__(self, model: str):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model

    def ask(self, question: str) -> Answer:
        tool = {"type": "web_search_20260318", "name": "web_search", "max_uses": 5, "user_location": LOCATION}
        messages: list[dict] = [{"role": "user", "content": question}]
        text, sources = [], []
        for _ in range(4):  # la recherche côté serveur peut demander une reprise (pause_turn)
            msg = self.client.messages.create(model=self.model, max_tokens=4000, tools=[tool], messages=messages)
            from .llm import _track
            _track(self.model, msg, "Visibilité IA")
            for block in msg.content:
                if block.type == "text":
                    text.append(block.text)
                    for c in getattr(block, "citations", None) or []:
                        if getattr(c, "url", None):
                            sources.append({"url": c.url, "title": getattr(c, "title", "") or ""})
            if msg.stop_reason != "pause_turn":
                break
            messages = [messages[0], {"role": "assistant", "content": msg.content}]
        return Answer("".join(text), sources)


def engines_from_env(settings=None) -> list[Engine]:
    env = os.environ
    out: list[Engine] = []
    if env.get("OPENAI_API_KEY"):
        out.append(OpenAIEngine(env["OPENAI_API_KEY"], env.get("OPENAI_MODEL", "gpt-6.2-sol")))
    if env.get("GEMINI_API_KEY"):
        out.append(GeminiEngine(env["GEMINI_API_KEY"], env.get("GEMINI_MODEL", "gemini-3.8-flash")))
    if env.get("MISTRAL_API_KEY"):
        out.append(MistralEngine(env["MISTRAL_API_KEY"], env.get("MISTRAL_MODEL", "mistral-medium-latest")))
    if env.get("ANTHROPIC_API_KEY"):
        out.append(ClaudeEngine(env.get("AI_CLAUDE_MODEL", "claude-sonnet-5-5")))
    return out


# ---- Panel de questions -----------------------------------------------------------------------
def get_prompts(db: Database) -> list[tuple[str, str]]:
    raw = db.get_kv(PROMPTS_KEY)
    return [tuple(x) for x in json.loads(raw)] if raw else list(DEFAULT_PROMPTS)


ARTICLE_KEY = "ai_prompts_articles"
ARTICLE_MAX = 4      # questions d'articles actives en même temps (+25 % de coût du panel au plus)
ARTICLE_WEEKS = 8    # suivies 8 semaines après publication


def article_questions(db: Database, today: date | None = None) -> list[dict]:
    items = json.loads(db.get_kv(ARTICLE_KEY) or "[]")
    if today:
        items = [i for i in items if i["fin"] >= today.isoformat()]
    return items


def add_article_questions(db: Database, url: str, questions: list[str], today: date) -> list[str]:
    """Questions clés d'un article publié : ajoutées au panel hebdomadaire pour voir s'il est cité."""
    items = article_questions(db, today)
    known = {normalize(i["question"]) for i in items} | {normalize(q) for _, q in get_prompts(db)}
    added = []
    for q in questions[:2]:
        q = q.strip()
        if q and normalize(q) not in known:
            items.append({"question": q, "url": url, "ajoutee": today.isoformat(),
                          "fin": (today + timedelta(weeks=ARTICLE_WEEKS)).isoformat()})
            known.add(normalize(q))
            added.append(q)
    db.set_kv(ARTICLE_KEY, json.dumps(items[-ARTICLE_MAX:], ensure_ascii=False))  # les plus anciennes sortent
    return added


def panel_prompts(db: Database, today: date) -> list[tuple[str, str]]:
    return get_prompts(db) + [("article", i["question"]) for i in article_questions(db, today)]


def parse_prompts(text: str) -> list[tuple[str, str]]:
    """Une question par ligne, préfixe facultatif « famille | »."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        fam, _, q = line.partition("|") if "|" in line else ("autre", "", line)
        out.append((fam.strip() or "autre", q.strip()))
    return out


# ---- Analyse d'une réponse ----------------------------------------------------------------------
def _domain(url: str, title: str = "") -> str:
    host = urlparse(url).netloc.lower().removeprefix("www.")
    if not host or "vertexaisearch" in host or "googleusercontent" in host:
        host = title.lower().removeprefix("www.")  # Gemini : le titre est le domaine
    return host


def score_answer(answer: Answer, competitors: list[str]) -> dict:
    low = answer.text.lower()
    positions = {}
    for p in BRAND_PATTERNS:
        m = re.search(p, low)
        if m:
            positions["SEO Scale"] = min(positions.get("SEO Scale", 10 ** 9), m.start())
    for comp in competitors:
        m = re.search(re.escape(normalize(comp)), normalize(answer.text))
        if m:
            positions[comp] = m.start()
    order = sorted(positions, key=positions.get)
    domains = [_domain(s["url"], s.get("title", "")) for s in answer.sources]
    return {
        "cite": "SEO Scale" in positions,
        "rang": order.index("SEO Scale") + 1 if "SEO Scale" in positions else None,
        "nb_acteurs_cites": len(order),
        "lien_site": any(OUR_DOMAIN in d for d in domains) or OUR_DOMAIN in low,
        "concurrents": [c for c in order if c != "SEO Scale"],
        "domaines": sorted(set(d for d in domains if d)),
    }


# ---- Stockage ----------------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    day TEXT NOT NULL,
    engine TEXT NOT NULL,
    famille TEXT NOT NULL,
    question TEXT NOT NULL,
    essai INTEGER NOT NULL,
    reponse TEXT,
    sources_json TEXT,
    score_json TEXT,
    erreur TEXT
);
"""


def ensure_schema(db: Database) -> None:
    with db.tx() as c:
        c.executescript(SCHEMA)


def is_due(db: Database, today: date) -> bool:
    last = db.get_kv(LAST_KEY)
    return not last or date.fromisoformat(last) <= today - timedelta(days=7)


def run_panel(db: Database, engines: list[Engine], today: date, competitors: list[str],
              log=lambda m: None, workers: int = 8) -> dict:
    """Pose tout le panel à toutes les IA (en parallèle) et enregistre les résultats."""
    ensure_schema(db)
    prompts = panel_prompts(db, today)
    jobs = [(e, fam, q, i) for e in engines for fam, q in prompts for i in range(1, REPETITIONS + 1)]

    def one(job):
        e, fam, q, i = job
        try:
            ans = e.ask(q)
            return e.name, fam, q, i, ans, score_answer(ans, competitors), None
        except Exception as exc:  # une IA en panne ne bloque pas les autres
            return e.name, fam, q, i, None, None, str(exc)[:300]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, jobs))
    with db.tx() as c:
        for name, fam, q, i, ans, score, err in results:
            c.execute(
                "INSERT INTO ai_checks (created_at, day, engine, famille, question, essai, reponse, sources_json, "
                "score_json, erreur) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now_iso(), today.isoformat(), name, fam, q, i, ans.text[:6000] if ans else None,
                 json.dumps(ans.sources[:30], ensure_ascii=False) if ans else None,
                 json.dumps(score, ensure_ascii=False) if score else None, err))
    db.set_kv(LAST_KEY, today.isoformat())
    errors = sum(1 for r in results if r[6])
    log(f"Visibilité IA : {len(results) - errors} réponses analysées, {errors} en erreur.")
    return summary(db)


def _rows(db: Database, day: str) -> list[dict]:
    rows = db._conn.execute("SELECT * FROM ai_checks WHERE day = ?", (day,)).fetchall()
    return [dict(r) | {"score": json.loads(r["score_json"]) if r["score_json"] else None} for r in rows]


def summary(db: Database) -> dict:
    """Dernier relevé comparé au précédent : part de voix par IA et par famille, concurrents, sources."""
    ensure_schema(db)
    days = [r[0] for r in db._conn.execute("SELECT DISTINCT day FROM ai_checks ORDER BY day DESC LIMIT 2")]
    if not days:
        return {"disponible": False}

    def stats(day):
        rows = [r for r in _rows(db, day) if r["score"]]
        by_engine, by_family = defaultdict(list), defaultdict(list)
        comp, domains = Counter(), Counter()
        for r in rows:
            by_engine[r["engine"]].append(r["score"]["cite"])
            by_family[r["famille"]].append(r["score"]["cite"])
            comp.update(set(r["score"]["concurrents"]))
            domains.update(r["score"]["domaines"])
        pct = lambda xs: round(100 * sum(xs) / len(xs)) if xs else None  # noqa: E731
        return {
            "jour": day,
            "reponses": len(rows),
            "erreurs": len(_rows(db, day)) - len(rows),
            "part_de_voix": pct([r["score"]["cite"] for r in rows]),
            "lien_vers_le_site": pct([r["score"]["lien_site"] for r in rows]),
            "rang_moyen_quand_cite": round(sum(r["score"]["rang"] for r in rows if r["score"]["rang"])
                                           / max(1, sum(1 for r in rows if r["score"]["rang"])), 1)
            if any(r["score"]["rang"] for r in rows) else None,
            "par_ia": {k: pct(v) for k, v in sorted(by_engine.items())},
            "par_famille": {k: pct(v) for k, v in sorted(by_family.items())},
            "concurrents": {k: round(100 * n / max(1, len(rows))) for k, n in comp.most_common(8)},
            "sources_les_plus_citees": [{"domaine": d, "reponses": n} for d, n in domains.most_common(12)],
            "extraits_ou_nous_sommes_cites": [
                {"ia": r["engine"], "question": r["question"], "extrait": _excerpt(r["reponse"])}
                for r in rows if r["score"]["cite"]][:5],
        }

    return {"disponible": True, "dernier": stats(days[0]), "precedent": stats(days[1]) if len(days) > 1 else None}


def _excerpt(text: str | None, width: int = 280) -> str:
    if not text:
        return ""
    low = text.lower()
    pos = min((m.start() for p in BRAND_PATTERNS if (m := re.search(p, low))), default=0)
    return text[max(0, pos - width // 2): pos + width // 2].replace("\n", " ")


def latest_rows(db: Database) -> list[dict]:
    ensure_schema(db)
    row = db._conn.execute("SELECT MAX(day) FROM ai_checks").fetchone()
    return _rows(db, row[0]) if row and row[0] else []

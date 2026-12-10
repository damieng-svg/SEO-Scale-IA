"""SEO Analyst : collecte Search Console, calculs fiables, enquête, faits et hypothèses.

Il constate et vérifie ; il ne décide pas (c'est le rôle du SEO Director).
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from .. import ai_visibility, extras, google_watch, impact, leads, tech_crawl
from . import competitor_watch, technical_seo
from ..analysis import Analysis, analyze
from ..profile import get_profile
from ..sources.gsc import period
from .base import Context
from .schemas import AnalystReport
from .tools import LIRE_PAGE, SEARCH_CONSOLE, lire_page_handler, search_console_handler, strict_schema, tool

AGENT = "seo_analyst"
HISTORY_KEY = "analyst_history"
VEILLE_KEY = "last_veille"


def collect(ctx: Context) -> Analysis | None:
    if ctx.gsc is None:
        ctx.log("Search Console non configurée : analyse ignorée.")
        return None
    cur_start, cur_end = period(28, today=ctx.today)
    prev_start, prev_end = period(28, offset_days=28, today=ctx.today)
    current = ctx.gsc.query(cur_start, cur_end, ["query", "page"], row_limit=5000)
    previous = ctx.gsc.query(prev_start, prev_end, ["query", "page"], row_limit=5000)
    # Par date : inclut les requêtes anonymisées, donc les vrais totaux du site
    d90_start, _ = period(90, today=ctx.today)
    daily = ctx.gsc.query(d90_start, cur_end, ["date"], row_limit=100)

    def between(a: date, b: date):
        return [r for r in daily if a.isoformat() <= r.keys[0] <= b.isoformat()]

    ctx.log(f"GSC : {len(current)} lignes ({cur_start} → {cur_end}), {len(previous)} lignes période précédente, "
            f"{len(daily)} jours.")
    result = analyze(current, previous, daily_current=between(cur_start, cur_end) or None,
                     daily_previous=between(prev_start, prev_end) or None, daily_90=daily or None,
                     key_queries=get_profile(ctx.db).get("requetes_cles"))
    ctx.db.save_metrics(
        cur_end.isoformat(),
        {
            "period": [cur_start.isoformat(), cur_end.isoformat()],
            "current": result.current.__dict__,
            "previous": result.previous.__dict__,
            "familles": result.familles,
            "requetes_cles": result.requetes_cles,
        },
    )
    return result


def history(ctx: Context) -> list[dict]:
    raw = ctx.db.get_kv(HISTORY_KEY)
    return json.loads(raw) if raw else []


def _save(ctx: Context, report: AnalystReport) -> None:
    items = [{"date": ctx.today.isoformat(), "resume": report.resume,
              "hypotheses": [h.model_dump() for h in report.hypotheses]}] + history(ctx)
    ctx.db.set_kv(HISTORY_KEY, json.dumps(items[:10], ensure_ascii=False))


FINISH = tool("rendre_analyse", "Rends ton analyse du jour (faits, anomalies vérifiées, hypothèses suivies).",
              strict_schema(AnalystReport)["properties"], list(AnalystReport.model_fields))


def is_veille_day(ctx: Context) -> bool:
    """Veille hebdomadaire (résultats de recherche, concurrents, IA) : une fois tous les 7 jours au plus."""
    last = ctx.db.get_kv(VEILLE_KEY)
    return not last or date.fromisoformat(last) <= ctx.today - timedelta(days=7)


AI_SEEN_KEY = "analyst_ai_seen"


def _applied_actions(ctx: Context) -> list[dict]:
    done = ctx.db.list_proposals(status="applied", limit=40)
    return [{"date": (p.get("applied_at") or p.get("decided_at") or p["created_at"])[:10], "type": p["kind"],
             "action": p["title"]} for p in done if p["kind"] in ("meta_update", "article_draft", "tech_fix")][:15]


def _extras_for(ctx: Context, weekly: bool) -> dict:
    data = extras.latest(ctx.db)
    if not weekly:
        data.pop("hebdomadaire", None)
    return data or {"connecte": False}


def _tech_for(ctx: Context, weekly: bool) -> dict:
    """Le flash ne voit que l'évolution (régressions, changements) ; l'analyse hebdo voit tout."""
    data = tech_crawl.summary(technical_seo.latest(ctx.db))
    if weekly or not data.get("disponible"):
        return data
    return {k: data[k] for k in ("jour", "score_sante", "score_precedent", "evolution")}


def report(ctx: Context, analysis: Analysis) -> AnalystReport:
    """Flash quotidien économe, ou analyse hebdomadaire complète (recherche web, relevé IA)."""
    profile = get_profile(ctx.db)
    weekly = is_veille_day(ctx)
    data = analysis.to_dict()
    data.pop("top_queries", None)
    if not weekly:  # le flash n'a pas besoin de tout le détail
        for k in ("tendance_hebdo", "cannibalisation"):
            data.pop(k, None)
    previous = history(ctx)[:3 if weekly else 1]
    ai = ai_visibility.summary(ctx.db)
    ai_new = bool(ai.get("disponible")) and ctx.db.get_kv(AI_SEEN_KEY) != ai["dernier"]["jour"]
    if ai.get("disponible") and not ai_new:
        ai = {"disponible": True, "deja_commente": True, "jour": ai["dernier"]["jour"],
              "part_de_voix": ai["dernier"]["part_de_voix"]}
    prompt = "\n\n".join([
        f"Nous sommes le {ctx.today.isoformat()}.",
        ("## Mode : ANALYSE HEBDOMADAIRE (complète, recherche web disponible)\nRegarde la page de résultats de "
         "2 ou 3 requêtes qui rapportent (annonces, pack local, réponse IA, concurrents) et vérifie s'il y a eu "
         "une mise à jour de Google récemment. Précise que la recherche web n'est pas une capture exacte de Google.")
        if weekly else "## Mode : FLASH QUOTIDIEN (court, seulement ce qui a changé, pas de recherche web)",
        "## Constats calculés (28 j vs 28 j précédents, totaux du site incluant les requêtes masquées par Google)\n"
        + json.dumps(data, ensure_ascii=False),
        "## Actions appliquées sur le site et impact mesuré\n"
        + json.dumps({"actions": _applied_actions(ctx), "impacts": impact.summary(ctx.db, limit=10)},
                     ensure_ascii=False),
        "## GA4 (quotidien) et, si nouveau cette semaine, Bing Webmaster + indexation Google\n"
        + json.dumps(_extras_for(ctx, weekly), ensure_ascii=False),
        "## Registre des rendez-vous\n" + json.dumps(leads.summary(ctx.db, ctx.today), ensure_ascii=False),
        "## Santé technique (contrôle quotidien du site)\n" + json.dumps(_tech_for(ctx, weekly), ensure_ascii=False),
        "## Mises à jour de Google (core updates, anti-spam : à croiser avec toute variation de trafic)\n"
        + json.dumps(google_watch.for_agents(ctx.db), ensure_ascii=False),
        "## Veille concurrents (positions Google réelles relevées chaque semaine par DataForSEO)\n"
        + json.dumps(competitor_watch.for_agents(ctx.db), ensure_ascii=False),
        "## Visibilité dans les IA (relevé hebdomadaire ChatGPT / Gemini / Mistral / Claude)"
        + (" : NOUVEAU RELEVÉ, à analyser\n" if ai_new else "\n") + json.dumps(ai, ensure_ascii=False),
        "## Tes analyses précédentes (hypothèses à faire évoluer)\n"
        + (json.dumps(previous, ensure_ascii=False) if previous else "Aucune : c'est ta première analyse."),
        "## Concurrents\n" + ", ".join(profile.get("concurrents") or []),
        "Vérifie les anomalies importantes avec tes outils, puis appelle `rendre_analyse`.",
    ])
    result = ctx.llm.run_agent(
        system=ctx.system_prompt(AGENT), prompt=prompt, tools=[SEARCH_CONSOLE, LIRE_PAGE, FINISH],
        handlers={"search_console": search_console_handler(ctx), "lire_page": lire_page_handler(ctx)},
        finish_tool="rendre_analyse", max_turns=15 if weekly else 6, effort="medium" if weekly else "low",
        web_search=weekly,
    )
    out = AnalystReport.model_validate(result)
    if weekly:
        ctx.db.set_kv(VEILLE_KEY, ctx.today.isoformat())
    if ai_new:
        ctx.db.set_kv(AI_SEEN_KEY, ai["dernier"]["jour"])
    _save(ctx, out)
    return out

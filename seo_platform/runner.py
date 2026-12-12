"""Point d'entrée de l'exécution quotidienne."""
from __future__ import annotations

import threading

from .agents.base import Context
from .agents.seo_director import run_day
from . import costs
from .ai_visibility import engines_from_env
from .config import Settings
from .db import Database
from .llm import ClaudeLLM, LLM
from .sources.gsc import GoogleSearchConsole, SearchConsole
from .sources.site import HttpSiteReader, SiteReader

_lock = threading.Lock()


def build_context(settings: Settings, db: Database, llm: LLM | None = None, gsc: SearchConsole | None = None,
                  site: SiteReader | None = None, ai_engines: list | None = None) -> Context:
    if gsc is None and settings.gsc_enabled:
        gsc = GoogleSearchConsole(settings.gsc_property, settings.gsc_credentials_json, settings.gsc_credentials_file)
    return Context(
        settings=settings,
        db=db,
        llm=llm or ClaudeLLM(settings.anthropic_model, settings.anthropic_model_light),
        site=site or HttpSiteReader(settings.site_url),
        gsc=gsc,
        ai_engines=ai_engines if ai_engines is not None else (engines_from_env() if llm is None else []),
        **(_extra_sources(settings) if llm is None else {}),
        webflow_mcp=_webflow_mcp(db) if llm is None else None,
    )


def _webflow_mcp(db: Database):
    from .sources.webflow_mcp import WebflowMCP

    mcp = WebflowMCP(db)
    return mcp if mcp.connected else None


def _extra_sources(settings: Settings) -> dict:
    """Bing, cal.com et GA4 ne sont branchés que si leurs clés sont présentes (jamais dans les tests)."""
    from .sources.pagespeed import PageSpeed

    from .google_watch import _get

    out: dict = {"pagespeed": PageSpeed(settings.pagespeed_api_key), "google_feeds": _get}
    import os

    if os.environ.get("GEMINI_API_KEY"):  # deuxième avis sur les articles, même clé que le panel IA
        from .article_review import GeminiReviewer
        out["second_reviewer"] = GeminiReviewer(os.environ["GEMINI_API_KEY"], os.environ.get(
            "GEMINI_REVIEW_MODEL", os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")))
    if settings.dataforseo_login and settings.dataforseo_password:
        from .sources.dataforseo import DataForSEO
        out["dataforseo"] = DataForSEO(settings.dataforseo_login, settings.dataforseo_password)
    if settings.bing_api_key:
        from .sources.bing import BingWebmaster
        out["bing"] = BingWebmaster(settings.bing_api_key, settings.gsc_property)
    if settings.calcom_api_key:
        from .sources.calcom import CalCom
        out["calcom"] = CalCom(settings.calcom_api_key)
    if settings.clarity_api_token:
        from .sources.clarity import Clarity
        out["clarity"] = Clarity(settings.clarity_api_token, settings.clarity_project_id)
    if settings.ga4_property_id and settings.gsc_enabled:
        from .sources.ga4 import GA4
        out["ga4"] = GA4(settings.ga4_property_id, settings.gsc_credentials_json, settings.gsc_credentials_file)
    return out


def run_once(ctx: Context) -> dict | None:
    """Lance une journée de travail. Renvoie None si une exécution est déjà en cours."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        ctx.run_id = ctx.db.start_run()
        b = costs.begin_run(ctx.db, ctx.today)
        ctx.log(f"Début de la journée de travail des agents (plafond Claude : {b['plafond_mois_usd'] or 'aucun'} $ par "
                f"mois, déjà {b['mois_usd']} $ ce mois-ci).")
        try:
            result = run_day(ctx)
        except Exception as exc:
            ctx.log(f"Échec global : {exc}")
            costs.flush(ctx.db, ctx.run_id, ctx.today)
            ctx.db.finish_run(ctx.run_id, "failed", None)
            raise
        result["cout_usd"] = costs.flush(ctx.db, ctx.run_id, ctx.today)
        blocked = costs.save_blocked(ctx.db, ctx.today)
        if blocked:
            result["budget_bloque"] = blocked
            ctx.log(f"Plafond Claude atteint : {blocked['nb_missions']} mission(s) et {blocked['nb_taches']} tâche(s) "
                    f"bloquées (environ {blocked['estimation_bloque_usd']} $).")
        status = "partial" if result["errors"] else "ok"
        ctx.db.finish_run(ctx.run_id, status, result)
        ctx.log("Fin de la journée de travail.")
        return result
    finally:
        costs.end_run()
        _lock.release()

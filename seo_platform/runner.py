"""Point d'entrée de l'exécution quotidienne."""
from __future__ import annotations

import threading

from .agents.base import Context
from .agents.seo_director import run_day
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
        llm=llm or ClaudeLLM(settings.anthropic_model),
        site=site or HttpSiteReader(settings.site_url),
        gsc=gsc,
        ai_engines=ai_engines if ai_engines is not None else (engines_from_env() if llm is None else []),
    )


def run_once(ctx: Context) -> dict | None:
    """Lance une journée de travail. Renvoie None si une exécution est déjà en cours."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        ctx.run_id = ctx.db.start_run()
        ctx.log("Début de la journée de travail des agents.")
        try:
            result = run_day(ctx)
        except Exception as exc:
            ctx.log(f"Échec global : {exc}")
            ctx.db.finish_run(ctx.run_id, "failed", None)
            raise
        status = "partial" if result["errors"] else "ok"
        ctx.db.finish_run(ctx.run_id, status, result)
        ctx.log("Fin de la journée de travail.")
        return result
    finally:
        _lock.release()

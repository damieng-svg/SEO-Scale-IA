"""Données complémentaires : GA4 et cal.com chaque jour (sans IA, donc gratuit),
Bing Webmaster et inspection d'indexation Google une fois par semaine."""
from __future__ import annotations

import json
from datetime import date, timedelta

from .sources.gsc import google_ai_summary, inspect_urls

DAILY_KEY, WEEKLY_KEY = "extras_daily", "extras_weekly"
MAX_INSPECTIONS = 20


def collect_daily(ctx) -> list[str]:
    done = []
    if ctx.calcom is not None:
        from .sources.calcom import sync
        n = sync(ctx.db, ctx.calcom, ctx.today)
        if n:
            done.append(f"{n} réservation(s) cal.com importée(s) dans le registre : indique leur source")
    if ctx.ga4 is not None:
        ctx.db.set_kv(DAILY_KEY, json.dumps({"jour": ctx.today.isoformat(), "ga4": ctx.ga4.summary(ctx.today)},
                                            ensure_ascii=False))
    return done


def weekly_due(ctx) -> bool:
    raw = ctx.db.get_kv(WEEKLY_KEY)
    return not raw or date.fromisoformat(json.loads(raw)["jour"]) <= ctx.today - timedelta(days=7)


def collect_weekly(ctx) -> list[str]:
    if not weekly_due(ctx) or (ctx.bing is None and getattr(ctx.gsc, "service", None) is None
                               and not hasattr(ctx.gsc, "query_ai")):
        return []
    data: dict = {"jour": ctx.today.isoformat()}
    done = []
    if ctx.bing is not None:
        try:
            data["bing"] = ctx.bing.summary(ctx.today)
            done.append("Relevé Bing Webmaster")
        except Exception as exc:
            data["bing"] = {"erreur": str(exc)[:200]}
    if hasattr(ctx.gsc, "query_ai"):
        try:
            data["ia_google"] = google_ai_summary(ctx.gsc, ctx.today)
            done.append("Relevé Google IA (AI Overviews, mode IA)")
        except Exception as exc:  # fonctionnalité récente : une erreur n'arrête pas le reste
            data["ia_google"] = {"disponible": False, "erreur": str(exc)[:200]}
    if getattr(ctx.gsc, "service", None) is not None:
        urls = [ctx.settings.site_url] + [u for u in ctx.site.sitemap_urls() if u != ctx.settings.site_url]
        results = inspect_urls(ctx.gsc, ctx.settings.gsc_property, urls[:MAX_INSPECTIONS])
        data["indexation_google"] = {
            "pages_controlees": len(results),
            "problemes": [r for r in results if r.get("erreur") or r.get("verdict") != "PASS"
                          or (r.get("canonique_google") and r.get("canonique_declaree")
                              and r["canonique_google"] != r["canonique_declaree"])],
        }
        done.append(f"Contrôle d'indexation Google ({len(results)} pages)")
    ctx.db.set_kv(WEEKLY_KEY, json.dumps(data, ensure_ascii=False))
    return done


def latest(db) -> dict:
    out = {}
    for key, name in ((DAILY_KEY, "quotidien"), (WEEKLY_KEY, "hebdomadaire")):
        raw = db.get_kv(key)
        if raw:
            out[name] = json.loads(raw)
    return out

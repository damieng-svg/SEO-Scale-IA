"""Volumes de recherche avec un budget plafonné : cache de 30 jours et nombre d'appels limité par mois."""
from __future__ import annotations

import json
from datetime import date, timedelta

from . import costs
from .analysis import normalize

CACHE_KEY = "keyword_volumes"
CACHE_DAYS = 30


def _calls_key(today: date) -> str:
    return f"dataforseo_calls:{today:%Y-%m}"


def calls_this_month(db, today: date) -> int:
    return int(db.get_kv(_calls_key(today)) or 0)


def budget(db, settings, today: date) -> dict:
    used = calls_this_month(db, today)
    return {"appels_ce_mois": used, "plafond": settings.dataforseo_max_calls,
            "restants": max(0, settings.dataforseo_max_calls - used)}


def volumes(ctx, keywords: list[str]) -> dict[str, dict]:
    """Volumes mensuels Google France. Ne paie que les mots-clés absents du cache, en un seul appel."""
    client = getattr(ctx, "dataforseo", None)
    cache = json.loads(ctx.db.get_kv(CACHE_KEY) or "{}")
    fresh_after = (ctx.today - timedelta(days=CACHE_DAYS)).isoformat()
    wanted = list(dict.fromkeys(k.strip().lower() for k in keywords if k.strip()))[:1000]
    out = {k: cache[k] for k in wanted if k in cache and cache[k].get("jour", "") >= fresh_after}
    missing = [k for k in wanted if k not in out]
    if not missing or client is None:
        return out | {k: {"volume": None, "note": "pas de donnée (DataForSEO non connecté)"} for k in missing
                      if client is None}
    if calls_this_month(ctx.db, ctx.today) >= ctx.settings.dataforseo_max_calls:
        ctx.log("DataForSEO : plafond mensuel atteint, volumes non mis à jour.")
        return out | {k: {"volume": None, "note": "plafond mensuel DataForSEO atteint"} for k in missing}
    ctx.db.set_kv(_calls_key(ctx.today), str(calls_this_month(ctx.db, ctx.today) + 1))
    costs.track("dataforseo", "search_volume", usage="Volumes de recherche (DataForSEO)")
    result = client.search_volume(missing)
    by_norm = {normalize(k): v for k, v in result.items()}
    for k in missing:
        v = result.get(k) or by_norm.get(normalize(k)) or {"volume": 0}
        cache[k] = v | {"jour": ctx.today.isoformat()}
        out[k] = cache[k]
    ctx.db.set_kv(CACHE_KEY, json.dumps(cache, ensure_ascii=False))
    return out

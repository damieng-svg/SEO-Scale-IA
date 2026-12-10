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


SERP_CACHE_KEY = "serp_cache"
RANK_DEPTH = 30


def _serp_key(today: date) -> str:
    return f"dataforseo_serp:{today:%Y-%m}"


def serp_budget(db, settings, today: date) -> dict:
    used = int(db.get_kv(_serp_key(today)) or 0)
    return {"pages_google_ce_mois": used, "plafond": settings.dataforseo_max_serp,
            "restantes": max(0, settings.dataforseo_max_serp - used)}


def _rank_key(today: date) -> str:
    return f"dataforseo_rank:{today:%Y-%m}"


def rank_budget(db, settings, today: date) -> dict:
    used = int(db.get_kv(_rank_key(today)) or 0)
    return {"suivis_ce_mois": used, "plafond": settings.dataforseo_max_rank,
            "restants": max(0, settings.dataforseo_max_rank - used)}


def serp(ctx, keyword: str, max_age_days: int = CACHE_DAYS, cap: str = "serp") -> dict:
    """Vraie page Google France pour une requête (cache, plafond mensuel séparé des volumes).

    cap="serp" : briefs (cache 30 jours) ; cap="rank" : suivi hebdomadaire des positions (plafond à part)."""
    client = getattr(ctx, "dataforseo", None)
    k = keyword.strip().lower()
    cache = json.loads(ctx.db.get_kv(SERP_CACHE_KEY) or "{}")
    fresh_after = (ctx.today - timedelta(days=max_age_days)).isoformat()
    hit = cache.get(k) or cache.get(normalize(k))
    deep_enough = cap != "rank" or hit and hit.get("profondeur", 10) >= RANK_DEPTH  # une page de brief n'a que 10 résultats
    if hit and hit.get("jour", "") >= fresh_after and deep_enough:
        return hit
    if client is None:
        return {"indisponible": "DataForSEO non connecté : utilise web_search."}
    key, limit = ((_rank_key(ctx.today), ctx.settings.dataforseo_max_rank) if cap == "rank"
                  else (_serp_key(ctx.today), ctx.settings.dataforseo_max_serp))
    used = int(ctx.db.get_kv(key) or 0)
    if used >= limit:
        ctx.log("DataForSEO : plafond mensuel de pages Google atteint.")
        return {"indisponible": "plafond mensuel atteint : utilise web_search."}
    ctx.db.set_kv(key, str(used + 1))
    costs.track("dataforseo", "serp_30" if cap == "rank" else "serp",
                usage="Suivi des positions (DataForSEO)" if cap == "rank" else "Page Google (DataForSEO)")
    # suivi des positions : 30 premiers résultats (voir les progrès en pages 2 et 3) ; briefs : 10
    depth = RANK_DEPTH if cap == "rank" else 10
    out = (client.serp(k, depth=depth) if cap == "rank" else client.serp(k)) | {"jour": ctx.today.isoformat(),
                                                                               "profondeur": depth}
    keep_after = (ctx.today - timedelta(days=CACHE_DAYS)).isoformat()
    cache = {q: v for q, v in cache.items() if v.get("jour", "") >= keep_after}
    cache[k] = out
    ctx.db.set_kv(SERP_CACHE_KEY, json.dumps(cache, ensure_ascii=False))
    return out

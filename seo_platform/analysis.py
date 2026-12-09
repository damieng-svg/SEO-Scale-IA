"""Calculs déterministes sur les données Search Console (aucun appel à Claude ici).

Les agents reçoivent ces constats chiffrés plutôt que des données brutes : c'est plus
fiable et beaucoup moins coûteux en tokens.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from urllib.parse import urlparse

from .sources.gsc import Row

# CTR moyen attendu par position (ordre de grandeur, résultats organiques FR)
EXPECTED_CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.02}

# Requêtes de marque (exclues des opportunités)
BRAND_TERMS = ("seo scale", "seo-avocat", "seo avocat.fr", "valerie cama", "cama")


def expected_ctr(position: float) -> float:
    return EXPECTED_CTR.get(max(1, round(position)), 0.01)


@dataclass
class Totals:
    clicks: float = 0
    impressions: float = 0
    ctr: float = 0
    position: float = 0


@dataclass
class Analysis:
    current: Totals
    previous: Totals
    striking_distance: list[dict] = field(default_factory=list)   # requêtes en position 4-20
    low_ctr_pages: list[dict] = field(default_factory=list)       # pages qui sous-performent en CTR
    position_drops: list[dict] = field(default_factory=list)      # requêtes en recul
    cannibalisation: list[dict] = field(default_factory=list)     # plusieurs pages sur une requête
    top_queries: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def is_brand(query: str) -> bool:
    q = query.lower()
    return any(t in q for t in BRAND_TERMS)


def totals(rows: list[Row]) -> Totals:
    clicks = sum(r.clicks for r in rows)
    imps = sum(r.impressions for r in rows)
    pos = sum(r.position * r.impressions for r in rows) / imps if imps else 0
    return Totals(round(clicks), round(imps), round(clicks / imps, 4) if imps else 0, round(pos, 1))


def _by_query(rows: list[Row]) -> dict[str, dict]:
    """Agrège des lignes (query, page) par requête."""
    agg: dict[str, dict] = defaultdict(lambda: {"clicks": 0.0, "impressions": 0.0, "pos_w": 0.0, "pages": {}})
    for r in rows:
        q, page = r.keys[0], r.keys[1] if len(r.keys) > 1 else ""
        a = agg[q]
        a["clicks"] += r.clicks
        a["impressions"] += r.impressions
        a["pos_w"] += r.position * r.impressions
        a["pages"][page] = a["pages"].get(page, 0) + r.impressions
    out = {}
    for q, a in agg.items():
        imps = a["impressions"]
        out[q] = {
            "query": q,
            "clicks": round(a["clicks"]),
            "impressions": round(imps),
            "ctr": round(a["clicks"] / imps, 4) if imps else 0,
            "position": round(a["pos_w"] / imps, 1) if imps else 0,
            "pages": a["pages"],
        }
    return out


def _by_page(rows: list[Row]) -> dict[str, dict]:
    agg: dict[str, dict] = defaultdict(lambda: {"clicks": 0.0, "impressions": 0.0, "pos_w": 0.0, "queries": []})
    for r in rows:
        q, page = r.keys[0], r.keys[1]
        a = agg[page]
        a["clicks"] += r.clicks
        a["impressions"] += r.impressions
        a["pos_w"] += r.position * r.impressions
        a["queries"].append((r.impressions, q))
    out = {}
    for page, a in agg.items():
        imps = a["impressions"]
        out[page] = {
            "page": page,
            "path": urlparse(page).path or "/",
            "clicks": round(a["clicks"]),
            "impressions": round(imps),
            "ctr": round(a["clicks"] / imps, 4) if imps else 0,
            "position": round(a["pos_w"] / imps, 1) if imps else 0,
            "top_queries": [q for _, q in sorted(a["queries"], reverse=True)[:5]],
        }
    return out


def analyze(current: list[Row], previous: list[Row], *, min_impressions: int = 30) -> Analysis:
    """`current` et `previous` : lignes GSC avec dimensions [query, page] sur deux périodes égales."""
    cq, pq = _by_query(current), _by_query(previous)
    cp = _by_page(current)
    result = Analysis(current=totals(current), previous=totals(previous))

    non_brand = [q for q in cq.values() if not is_brand(q["query"])]
    result.top_queries = [
        {k: v for k, v in q.items() if k != "pages"}
        for q in sorted(cq.values(), key=lambda x: -x["impressions"])[:30]
    ]

    result.striking_distance = [
        {k: v for k, v in q.items() if k != "pages"} | {"main_page": max(q["pages"], key=q["pages"].get)}
        for q in sorted(non_brand, key=lambda x: -x["impressions"])
        if 4 <= q["position"] <= 20 and q["impressions"] >= min_impressions
    ][:15]

    for p in sorted(cp.values(), key=lambda x: -x["impressions"]):
        if p["impressions"] >= 100 and p["position"] <= 12:
            exp = expected_ctr(p["position"])
            if p["ctr"] < exp * 0.6:
                result.low_ctr_pages.append(p | {"expected_ctr": exp})
    result.low_ctr_pages = result.low_ctr_pages[:5]

    for q, cur in cq.items():
        prev = pq.get(q)
        if not prev or is_brand(q) or prev["impressions"] < min_impressions:
            continue
        delta = cur["position"] - prev["position"]
        if delta >= 3:
            result.position_drops.append({
                "query": q,
                "position_before": prev["position"],
                "position_now": cur["position"],
                "impressions_now": cur["impressions"],
                "clicks_before": prev["clicks"],
                "clicks_now": cur["clicks"],
            })
    result.position_drops.sort(key=lambda d: -d["impressions_now"])
    result.position_drops = result.position_drops[:10]

    for q in non_brand:
        total = sum(q["pages"].values())
        competing = [p for p, imp in q["pages"].items() if total and imp / total >= 0.15]
        if len(competing) >= 2 and q["impressions"] >= min_impressions:
            result.cannibalisation.append({"query": q["query"], "impressions": q["impressions"], "pages": competing})
    result.cannibalisation = result.cannibalisation[:10]
    return result

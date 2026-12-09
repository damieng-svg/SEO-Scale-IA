"""Calculs déterministes sur les données Search Console (aucun appel à Claude ici).

Les agents reçoivent ces constats chiffrés plutôt que des données brutes : c'est plus
fiable et beaucoup moins coûteux en tokens. Chaque constat porte un niveau de confiance,
parce qu'avec quelques dizaines de clics par mois une grande partie des variations est du bruit.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from urllib.parse import urlparse

from .sources.gsc import Row

# CTR moyen attendu par position (ordre de grandeur, résultats organiques FR)
EXPECTED_CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.02}

# Requêtes de marque (exclues des opportunités)
BRAND_TERMS = ("seo scale", "seo-avocat", "seo avocat.fr", "valerie cama", "cama")

# Requêtes « qui rapportent » par défaut (modifiables dans « Agence & plan »)
DEFAULT_KEY_QUERIES = [
    "agence seo avocat", "consultant seo avocat", "seo avocat", "référencement avocat",
    "référencement local avocat", "trouver des clients avocat", "marketing avocat",
]

# Familles de requêtes : ordre = priorité de classement
FAMILIES = {
    "marque": "Marque SEO Scale",
    "commerciale": "Cherche un prestataire (agence, consultant…)",
    "seo_avocat": "SEO / référencement pour avocat",
    "local": "Visibilité locale (Google Maps, fiche…)",
    "acquisition": "Trouver des clients / marketing avocat",
    "autre_avocat": "Autre sujet avocat",
    "hors_cible": "Hors cible (pas d'avocat dans la requête, autres sites)",
}
MONEY_FAMILIES = ("commerciale", "seo_avocat", "local", "acquisition")

_LEGAL = ("avocat", "cabinet", "juridique", "juriste", "barreau", "droit")
_OFF_TARGET = ("vite-un-avocat", "vite un avocat", "doctrine", "legalstart", "captain contrat")


def normalize(query: str) -> str:
    """Clé de regroupement : minuscules, sans accents ni pluriel simple. « Référencement avocats » = « referencement avocat »."""
    q = unicodedata.normalize("NFKD", query.lower())
    q = "".join(c for c in q if not unicodedata.combining(c))
    words = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[\w.-]+", q)]
    return " ".join(words)


def family(query: str) -> str:
    n = normalize(query)
    if is_brand(query):
        return "marque"
    if any(t in n for t in _OFF_TARGET) or not any(t in n for t in _LEGAL):
        return "hors_cible"
    if any(w in n.split() for w in ("agence", "consultant", "expert", "prestataire", "freelance", "societe", "specialiste")):
        return "commerciale"
    if any(t in n for t in ("local", "maps", "my business", "google business", "fiche google", "gmb")):
        return "local"
    if any(t in n for t in ("seo", "referencement", "visibilite", "positionnement", "site internet", "google")):
        return "seo_avocat"
    if any(t in n for t in ("client", "acquisition", "prospect", "clientele", "marketing", "developper", "communication")):
        return "acquisition"
    return "autre_avocat"


def expected_ctr(position: float) -> float:
    return EXPECTED_CTR.get(max(1, round(position)), 0.01)


def confidence(impressions: float) -> str:
    """Fiabilité d'une position ou d'un CTR selon le volume d'impressions."""
    return "forte" if impressions >= 200 else "moyenne" if impressions >= 60 else "faible"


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
    position_drops: list[dict] = field(default_factory=list)      # reculs significatifs
    a_surveiller: list[dict] = field(default_factory=list)        # variations trop faibles pour conclure
    cannibalisation: list[dict] = field(default_factory=list)     # plusieurs pages sur une requête
    familles: list[dict] = field(default_factory=list)            # visibilité par famille d'intention
    requetes_cles: list[dict] = field(default_factory=list)       # suivi des requêtes qui rapportent
    tendance_hebdo: list[dict] = field(default_factory=list)      # 13 dernières semaines
    qualite_donnees: dict = field(default_factory=dict)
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
    """Agrège des lignes (query, page) par requête normalisée (variantes d'accents et de pluriel fusionnées)."""
    agg: dict[str, dict] = defaultdict(lambda: {"clicks": 0.0, "impressions": 0.0, "pos_w": 0.0, "pages": {},
                                                "variants": defaultdict(float)})
    for r in rows:
        q, page = r.keys[0], r.keys[1] if len(r.keys) > 1 else ""
        a = agg[normalize(q)]
        a["clicks"] += r.clicks
        a["impressions"] += r.impressions
        a["pos_w"] += r.position * r.impressions
        a["pages"][page] = a["pages"].get(page, 0) + r.impressions
        a["variants"][q] += r.impressions
    out = {}
    for key, a in agg.items():
        imps = a["impressions"]
        variants = sorted(a["variants"], key=a["variants"].get, reverse=True)
        out[key] = {
            "query": variants[0],
            "variantes": variants[1:5],
            "famille": family(variants[0]),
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


def _clean(q: dict) -> dict:
    return {k: v for k, v in q.items() if k != "pages"}


def _families(cq: dict, pq: dict) -> list[dict]:
    def agg(qs):
        out = defaultdict(lambda: [0.0, 0.0, 0.0])
        for q in qs.values():
            f = out[q["famille"]]
            f[0] += q["clicks"]
            f[1] += q["impressions"]
            f[2] += q["position"] * q["impressions"]
        return out

    cur, prev = agg(cq), agg(pq)
    total_imp = sum(v[1] for v in cur.values()) or 1
    rows = []
    for key, label in FAMILIES.items():
        c, p = cur.get(key, [0, 0, 0]), prev.get(key, [0, 0, 0])
        if not c[1] and not p[1]:
            continue
        rows.append({
            "famille": key, "libelle": label, "rapporte": key in MONEY_FAMILIES,
            "clics": round(c[0]), "clics_avant": round(p[0]),
            "impressions": round(c[1]), "impressions_avant": round(p[1]),
            "part_impressions": round(c[1] / total_imp, 3),
            "position": round(c[2] / c[1], 1) if c[1] else None,
            "position_avant": round(p[2] / p[1], 1) if p[1] else None,
        })
    return rows


def _key_queries(cq: dict, pq: dict, key_queries: list[str]) -> list[dict]:
    rows = []
    for kq in key_queries:
        k = normalize(kq)
        c, p = cq.get(k), pq.get(k)
        rows.append({
            "requete": kq,
            "impressions": c["impressions"] if c else 0, "clics": c["clicks"] if c else 0,
            "position": c["position"] if c else None,
            "position_avant": p["position"] if p else None,
            "page": max(c["pages"], key=c["pages"].get) if c else None,
            "confiance": confidence(min(c["impressions"] if c else 0, p["impressions"] if p else 0)),
        })
    return rows


def weekly(daily: list[Row]) -> list[dict]:
    """Lignes GSC par date → semaines (lundi), pour lire la tendance plutôt qu'un seul écart sur 28 jours."""
    weeks: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for r in daily:
        d = date.fromisoformat(r.keys[0])
        monday = date.fromordinal(d.toordinal() - d.weekday()).isoformat()
        w = weeks[monday]
        w[0] += r.clicks
        w[1] += r.impressions
        w[2] += r.position * r.impressions
        w[3] += 1
    return [{"semaine": k, "jours": int(w[3]), "clics": round(w[0]), "impressions": round(w[1]),
             "position": round(w[2] / w[1], 1) if w[1] else None}
            for k, w in sorted(weeks.items())][-13:]


def analyze(current: list[Row], previous: list[Row], *, min_impressions: int = 30,
            daily_current: list[Row] | None = None, daily_previous: list[Row] | None = None,
            daily_90: list[Row] | None = None, key_queries: list[str] | None = None) -> Analysis:
    """`current` et `previous` : lignes GSC [query, page] sur deux périodes égales.

    `daily_*` : lignes GSC [date] sur les mêmes périodes. Elles incluent les requêtes anonymisées
    par Google, donc donnent les vrais totaux du site (les lignes par requête les sous-estiment).
    """
    cq, pq = _by_query(current), _by_query(previous)
    cp = _by_page(current)
    result = Analysis(
        current=totals(daily_current) if daily_current else totals(current),
        previous=totals(daily_previous) if daily_previous else totals(previous),
    )
    visible = sum(r.impressions for r in current)
    result.qualite_donnees = {
        "impressions_avec_requete_connue": round(visible / result.current.impressions, 2) if result.current.impressions else None,
        "remarque": "Google masque les requêtes rares : les chiffres par requête n'additionnent pas le total du site.",
        "volume_faible": result.current.clicks < 100,
    }
    if daily_90:
        result.tendance_hebdo = weekly(daily_90)

    non_brand = [q for q in cq.values() if q["famille"] not in ("marque", "hors_cible")]
    result.top_queries = [_clean(q) for q in sorted(cq.values(), key=lambda x: -x["impressions"])[:30]]
    result.familles = _families(cq, pq)
    result.requetes_cles = _key_queries(cq, pq, key_queries or DEFAULT_KEY_QUERIES)

    result.striking_distance = [
        _clean(q) | {"main_page": max(q["pages"], key=q["pages"].get), "confiance": confidence(q["impressions"])}
        for q in sorted(non_brand, key=lambda x: (x["famille"] not in MONEY_FAMILIES, -x["impressions"]))
        if 4 <= q["position"] <= 20 and q["impressions"] >= min_impressions
    ][:15]

    for p in sorted(cp.values(), key=lambda x: -x["impressions"]):
        if p["impressions"] >= 100 and p["position"] <= 12:
            exp = expected_ctr(p["position"])
            expected_clicks = p["impressions"] * exp
            # écart significatif : au moins 2 écarts-types sous le nombre de clics attendu
            if p["ctr"] < exp * 0.6 and expected_clicks - p["clicks"] >= 2 * math.sqrt(expected_clicks):
                result.low_ctr_pages.append(p | {"expected_ctr": exp, "clics_attendus": round(expected_clicks)})
    result.low_ctr_pages = result.low_ctr_pages[:5]

    for key, cur in cq.items():
        prev = pq.get(key)
        if not prev or cur["famille"] in ("marque", "hors_cible") or prev["impressions"] < min_impressions:
            continue
        delta = cur["position"] - prev["position"]
        if delta >= 3:
            conf = confidence(min(cur["impressions"], prev["impressions"]))
            item = {
                "query": cur["query"], "famille": cur["famille"],
                "position_before": prev["position"], "position_now": cur["position"],
                "impressions_now": cur["impressions"], "clicks_before": prev["clicks"], "clicks_now": cur["clicks"],
                "confiance": conf,
            }
            (result.a_surveiller if conf == "faible" else result.position_drops).append(item)
    for lst in (result.position_drops, result.a_surveiller):
        lst.sort(key=lambda d: -d["impressions_now"])
    result.position_drops = result.position_drops[:10]
    result.a_surveiller = result.a_surveiller[:10]

    for q in non_brand:
        total = sum(q["pages"].values())
        competing = [p for p, imp in q["pages"].items() if total and imp / total >= 0.15]
        if len(competing) >= 2 and q["impressions"] >= min_impressions:
            result.cannibalisation.append({"query": q["query"], "impressions": q["impressions"], "pages": competing})
    result.cannibalisation = result.cannibalisation[:10]
    return result

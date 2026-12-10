"""Inventaire du contenu (sans IA) : ce que fait chaque page, ce qu'elle rapporte et quoi en faire.

Chaque semaine : requêtes et tendance de chaque page (Search Console), clics « Réserver » venus de la page
(GA4), statut (performante, à mettre à jour, en déclin, à fusionner, sans trafic), bilan des articles
publiés. Chaque mois : volumes de recherche des pages par matière (DataForSEO, un seul appel).
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlparse

from . import ai_visibility, extras, impact, keywords, tech_crawl
from .analysis import family, normalize
from .sources.gsc import period

INVENTORY_KEY, MATTER_KEY = "content_inventory", "matter_opportunities"
MIN_MATTER_VOLUME = 10  # recherches / mois cumulées : en dessous, pas de page dédiée (décision de Damien, 10/12/2026)
MATIERES = [
    "droit de la famille", "divorce", "droit du travail", "droit pénal", "droit immobilier", "droit des affaires",
    "droit fiscal", "dommage corporel", "droit des étrangers", "droit des successions", "droit routier",
    "droit de la santé", "droit public", "propriété intellectuelle", "droit bancaire", "droit de la construction",
]
PATTERNS = ["seo avocat {m}", "référencement avocat {m}", "site internet avocat {m}", "marketing avocat {m}"]


def _path(url: str) -> str:
    return (urlparse(url).path or "/").rstrip("/") or "/"


def _weekly_due(db, key: str, today: date, days: int = 7) -> bool:
    raw = db.get_kv(key)
    return not raw or date.fromisoformat(json.loads(raw)["jour"]) <= today - timedelta(days=days)


def _pages(ctx) -> list[str]:
    snap = json.loads(ctx.db.get_kv(tech_crawl.SNAPSHOT_KEY) or "null")
    if snap:
        return [u for u, _ in tech_crawl.ok_pages(snap["pages"])]
    return [tech_crawl._norm(u) for u in ctx.site.sitemap_urls()]


def _reservations_by_path(db) -> dict[str, int]:
    ga4 = (extras.latest(db).get("quotidien") or {}).get("ga4") or {}
    out: dict[str, int] = defaultdict(int)
    for e in ga4.get("evenements_cles", []):
        out[(e.get("page_entree") or "/").split("?")[0].rstrip("/") or "/"] += int(e.get("nombre") or 0)
    return dict(out)


def build(ctx) -> dict:
    cur_s, cur_e = period(28, today=ctx.today)
    prev_s, prev_e = period(28, 28, today=ctx.today)
    cur = ctx.gsc.query(cur_s, cur_e, ["query", "page"], 5000)
    prev = ctx.gsc.query(prev_s, prev_e, ["query", "page"], 5000)
    resa = _reservations_by_path(ctx.db)

    def agg(rows):
        pages: dict[str, dict] = defaultdict(lambda: {"clics": 0.0, "impressions": 0.0, "pos_w": 0.0, "q": {}})
        for r in rows:
            p = pages[_path(r.keys[1])]
            p["clics"] += r.clicks
            p["impressions"] += r.impressions
            p["pos_w"] += r.position * r.impressions
            q = p["q"].setdefault(normalize(r.keys[0]), {"requete": r.keys[0], "impressions": 0, "clics": 0, "pos_w": 0.0})
            q["impressions"] += r.impressions
            q["clics"] += r.clicks
            q["pos_w"] += r.position * r.impressions
        return pages

    now, before = agg(cur), agg(prev)
    owners: dict[str, list[tuple[str, float]]] = defaultdict(list)  # requête -> pages qui y répondent
    for path, p in now.items():
        for k, q in p["q"].items():
            if q["impressions"] >= 50:
                owners[k].append((path, q["impressions"]))
    rows = []
    for url in _pages(ctx):
        path = _path(url)
        p, b = now.get(path), before.get(path)
        imps = round(p["impressions"]) if p else 0
        clicks = round(p["clics"]) if p else 0
        pos = round(p["pos_w"] / p["impressions"], 1) if p and p["impressions"] else None
        top = sorted((p or {"q": {}})["q"].values(), key=lambda q: -q["impressions"])[:5]
        main = top[0] if top else None
        row = {
            "url": url, "clics": clicks, "clics_avant": round(b["clics"]) if b else 0,
            "impressions": imps, "impressions_avant": round(b["impressions"]) if b else 0, "position": pos,
            "requete_principale": main["requete"] if main else None,
            "famille": family(main["requete"]) if main else None,
            "requetes": [{"requete": q["requete"], "impressions": round(q["impressions"]), "clics": round(q["clics"]),
                          "position": round(q["pos_w"] / q["impressions"], 1) if q["impressions"] else None} for q in top],
            "clics_reserver_ga4": resa.get(path, 0),
        }
        shared = [o for o in owners.get(normalize(main["requete"]), []) if o[0] != path] if main else []
        if shared and main["impressions"] >= 50:
            row["statut"], row["raison"] = "a_fusionner", f"« {main['requete']} » partagée avec {shared[0][0]}"
        elif row["clics_avant"] >= 8 and clicks <= 0.7 * row["clics_avant"] or \
                row["impressions_avant"] >= 200 and imps <= 0.7 * row["impressions_avant"]:
            row["statut"], row["raison"] = "en_declin", (f"{row['clics_avant']} → {clicks} clics, "
                                                        f"{row['impressions_avant']} → {imps} impressions sur 28 j")
        elif main and main["impressions"] >= 100 and 4 <= row["requetes"][0]["position"] <= 30:
            mp = row["requetes"][0]["position"]
            row["statut"], row["raison"] = "a_mettre_a_jour", (
                f"« {main['requete']} » : {round(main['impressions'])} impressions en position {mp}, "
                + ("à portée du top 3" if mp < 11 else "page 2-3, à pousser en page 1"))
        elif imps < 30:
            row["statut"], row["raison"] = "sans_trafic", "moins de 30 impressions en 28 jours"
        else:
            row["statut"], row["raison"] = ("performante" if clicks >= 5 else "stable"), ""
        rows.append(row)
    order = {"en_declin": 0, "a_fusionner": 1, "a_mettre_a_jour": 2, "sans_trafic": 3, "performante": 4, "stable": 5}
    rows.sort(key=lambda r: (order[r["statut"]], -r["impressions"]))
    return {"jour": ctx.today.isoformat(), "periode": [cur_s.isoformat(), cur_e.isoformat()], "pages": rows,
            "bilan_articles": article_results(ctx.db, resa)}


def article_results(db, resa: dict[str, int] | None = None) -> list[dict]:
    """Bilan des articles publiés : avant / J+14 / J+28 et clics « Réserver » (pour apprendre ce qui rapporte)."""
    resa = resa if resa is not None else _reservations_by_path(db)
    out = []
    for r in impact.summary(db, limit=60):
        p = next((x for x in db.list_proposals(status="applied", kind="article_draft", limit=200)
                  if x["title"] == r["action"]), None)
        if not p:
            continue
        brief = db.get_proposal((p["payload"] or {}).get("brief_id") or 0) or {}
        out.append({"article": r["action"], "url": r["url"], "publie_le": r["appliquee_le"],
                    "requete_visee": (brief.get("payload") or {}).get("mot_cle_principal"),
                    "type": (brief.get("payload") or {}).get("type"),
                    "avant": r["avant_14j"], "j14": r["j14_sur_14j"], "j28": r["j28_sur_14j"],
                    "critere_succes": (brief.get("payload") or {}).get("critere_succes_j28") or r["critere_succes"],
                    "clics_reserver_ga4_28j": resa.get(_path(r["url"]), 0)})
    return out[:15]


def matter_opportunities(ctx) -> dict | None:
    """Une fois par mois : volume réel des recherches « SEO / référencement / site avocat + matière »."""
    if getattr(ctx, "dataforseo", None) is None:
        return None
    from . import leads

    seen = {normalize(r.get("matiere") or "") for r in leads.list_all(ctx.db, 200)}
    matieres = MATIERES + [m for m in seen if m and m not in {normalize(x) for x in MATIERES}][:10]
    kws = [p.format(m=m) for m in matieres for p in PATTERNS]
    vols = keywords.volumes(ctx, kws)
    pages = _pages(ctx)
    res = []
    for m in matieres:
        reqs = [{"requete": p.format(m=m), "volume": (vols.get(p.format(m=m)) or {}).get("volume")} for p in PATTERNS]
        total = sum(r["volume"] or 0 for r in reqs)
        slug = normalize(m).replace(" ", "-")
        res.append({"matiere": m, "volume_mensuel_total": total, "requetes": [r for r in reqs if r["volume"]],
                    "page_existante": next((u for u in pages if slug in normalize(u)), None),
                    "page_justifiee": total >= MIN_MATTER_VOLUME,
                    "demande_vue_dans_le_registre": normalize(m) in seen})
    res.sort(key=lambda r: -r["volume_mensuel_total"])
    return {"jour": ctx.today.isoformat(), "seuil": MIN_MATTER_VOLUME, "matieres": res}


def ai_gaps(db) -> list[dict]:
    """Questions du panel IA où SEO Scale n'est jamais cité, avec les concurrents cités à sa place."""
    by_q: dict[str, dict] = {}
    for r in ai_visibility.latest_rows(db):
        if not r.get("score"):
            continue
        q = by_q.setdefault(r["question"], {"question": r["question"], "famille": r["famille"], "cite": False,
                                            "concurrents": set(), "sources": set()})
        q["cite"] |= bool(r["score"]["cite"])
        q["concurrents"] |= set(r["score"].get("concurrents") or [])
        q["sources"] |= set(r["score"].get("domaines") or [])
    return [{"question": q["question"], "famille": q["famille"], "concurrents_cites": sorted(q["concurrents"]),
             "sources_citees": sorted(q["sources"])[:6]} for q in by_q.values() if not q["cite"]]


def collect(ctx) -> list[str]:
    done = []
    if ctx.gsc is not None and _weekly_due(ctx.db, INVENTORY_KEY, ctx.today):
        inv = build(ctx)
        ctx.db.set_kv(INVENTORY_KEY, json.dumps(inv, ensure_ascii=False))
        n = sum(r["statut"] in ("en_declin", "a_fusionner", "a_mettre_a_jour") for r in inv["pages"])
        done.append(f"Inventaire du contenu : {len(inv['pages'])} pages, {n} à retravailler")
    if _weekly_due(ctx.db, MATTER_KEY, ctx.today, days=28):
        try:
            mat = matter_opportunities(ctx)
        except Exception as exc:
            ctx.log(f"Volumes par matière en erreur : {exc}")
            mat = None
        if mat:
            ctx.db.set_kv(MATTER_KEY, json.dumps(mat, ensure_ascii=False))
            ok = [m["matiere"] for m in mat["matieres"] if m["page_justifiee"]]
            done.append(f"Volumes par matière : {len(ok)} matière(s) avec assez de recherches")
    return done


def latest(db) -> dict:
    return {"inventaire": json.loads(db.get_kv(INVENTORY_KEY) or "null"),
            "pages_par_matiere": json.loads(db.get_kv(MATTER_KEY) or "null")}


def brief_for_agents(db) -> dict:
    """Version compacte pour le Director et le Content Strategist."""
    data = latest(db)
    inv = data["inventaire"]
    out: dict = {"inventaire_disponible": bool(inv)}
    if inv:
        out["pages"] = [{k: r[k] for k in ("url", "statut", "raison", "clics", "clics_avant", "impressions", "position",
                                           "requete_principale", "clics_reserver_ga4")} for r in inv["pages"]]
        out["bilan_articles"] = inv.get("bilan_articles", [])
    mat = data["pages_par_matiere"]
    if mat:
        out["pages_par_matiere"] = {"seuil_volume": mat["seuil"], "justifiees": [
            {k: m[k] for k in ("matiere", "volume_mensuel_total", "requetes", "page_existante")}
            for m in mat["matieres"] if m["page_justifiee"]],
            "non_justifiees": [m["matiere"] for m in mat["matieres"] if not m["page_justifiee"]]}
    else:
        out["pages_par_matiere"] = "volumes non mesurés (DataForSEO non connecté) : aucune page par matière"
    out["questions_ia_ou_nous_sommes_absents"] = ai_gaps(db)
    return out

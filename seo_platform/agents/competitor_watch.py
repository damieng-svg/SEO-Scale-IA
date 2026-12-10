"""Veille concurrents : chaque semaine, positions réelles sur nos requêtes clés, nouveautés des concurrents
(plans de site, pages d'offre), citations dans les IA, sujets où ils sont classés et pas nous.

La collecte est faite par le code (DataForSEO plafonné, plans de site gratuits) ; une seule synthèse IA courte
par semaine. Les domaines des concurrents sont retrouvés automatiquement à partir de leurs noms (profil), et
Damien peut les corriger sur « Agence & plan ».
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlparse

from .. import ai_visibility, keywords
from ..profile import get_profile
from ..sources.site import parse_page
from .base import Context
from .schemas import CompetitorReport

AGENT = "competitor_watch"
KEY = "competitor_watch"
DOMAINS_KEY = "competitor_domains"
LOOKUP_KEY = "competitor_lookup"
OUR = "seo-avocat.fr"
MAX_QUERIES = 10
PRICE = re.compile(r"\d[\d  .]*\s?(?:€|euros?)(?:\s?(?:HT|TTC))?(?:\s?(?:/|par)\s?mois)?", re.I)
PROMISE = re.compile(r"[^.!?]*(?:garanti|rembours|sans engagement|résultats? en|exclusivit|1 seul cabinet|"
                     r"premi[eè]re page|top 3)[^.!?]*[.!?]", re.I)
# Annuaires et plateformes : affichés dans le top 10, mais pas comptés comme « vrais concurrents ».
NOT_AGENCIES = ("google.", "youtube.", "linkedin.", "facebook.", "wikipedia.", "village-justice.", "justifit.",
                "doctrine.", "legalplace.", "malt.", "codeur.", "semrush.", "journaldunet.", "neilpatel.",
                "seranking.", "alexia.", "pagesjaunes.", "avocat.fr", "cnb.avocat.fr", "reddit.", "indeed.")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode())


def _host(url: str) -> str:
    return (urlparse(url if "//" in url else "https://" + url).netloc or url).lower().removeprefix("www.")


def latest(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def is_due(db, today: date) -> bool:
    last = latest(db).get("jour")
    return not last or date.fromisoformat(last) <= today - timedelta(days=7)


# ---- 1. Qui sont-ils (domaines) ------------------------------------------------------------------

def _known_domains(ctx: Context) -> list[tuple[str, str]]:
    """(domaine, titre) déjà vus : pages Google en cache, sources des réponses IA."""
    seen = []
    for v in json.loads(ctx.db.get_kv(keywords.SERP_CACHE_KEY) or "{}").values():
        for r in v.get("resultats", []) or []:
            seen.append((_host(r.get("url") or r.get("domaine") or ""), r.get("titre") or ""))
    ai_visibility.ensure_schema(ctx.db)
    for row in ctx.db._conn.execute("SELECT sources_json FROM ai_checks WHERE sources_json IS NOT NULL "
                                    "ORDER BY id DESC LIMIT 400"):
        for src in json.loads(row["sources_json"]):
            seen.append((_host(src.get("url", "")), src.get("title", "")))
    return [s for s in seen if s[0]]


def resolve_domains(ctx: Context) -> dict[str, dict]:
    """Nom du concurrent -> domaine. Ordre : saisi par Damien, retrouvé dans nos données, recherche Google
    (une seule fois par nom, plafond des pages Google des briefs)."""
    profile = get_profile(ctx.db)
    names = profile.get("concurrents") or []
    manual = {_host(u): u for u in profile.get("sites_concurrents") or []}
    out = json.loads(ctx.db.get_kv(DOMAINS_KEY) or "{}")
    known = _known_domains(ctx)
    tried = json.loads(ctx.db.get_kv(LOOKUP_KEY) or "[]")
    for name in names:
        slug = _slug(name)
        hit = next((d for d in manual if slug and slug in _slug(d)), None)
        if hit:
            out[name] = {"domaine": hit, "source": "Damien"}
            continue
        if out.get(name, {}).get("domaine") or out.get(name, {}).get("refuses"):
            continue  # déjà trouvé, ou refusé par Damien : on attend son adresse
        dom = next((d for d, _ in known if slug and slug in _slug(d)), None) or next(
            (d for d, t in known if name.lower() in (t or "").lower()), None)
        if not dom and getattr(ctx, "dataforseo", None) is not None and name not in tried:
            tried.append(name)
            res = keywords.serp(ctx, f"{name} référencement avocats")
            rows = res.get("resultats", []) or []
            dom = next((_host(r["url"]) for r in rows if slug and slug in _slug(_host(r.get("url", "")))), None) or next(
                (_host(r["url"]) for r in rows if name.lower() in (r.get("titre") or "").lower()
                 and not _host(r["url"]).startswith(NOT_AGENCIES)), None)
        out[name] = {"domaine": dom or "", "source": "trouvé automatiquement (à confirmer)" if dom else "introuvable"}
    for d in manual:  # sites saisis sans nom correspondant
        if not any(v.get("domaine") == d for v in out.values()):
            out[d] = {"domaine": d, "source": "Damien"}
    ctx.db.set_kv(DOMAINS_KEY, json.dumps(out, ensure_ascii=False))
    ctx.db.set_kv(LOOKUP_KEY, json.dumps(tried, ensure_ascii=False))
    return out


# ---- 2. Positions réelles sur nos requêtes clés ----------------------------------------------------

def rankings(ctx: Context, domains: dict[str, dict]) -> list[dict]:
    names_by_domain = {v["domaine"]: n for n, v in domains.items() if v.get("domaine")}
    queries = (get_profile(ctx.db).get("requetes_cles") or [])[:MAX_QUERIES]
    out = []
    for q in queries:
        res = keywords.serp(ctx, q, max_age_days=6, cap="rank")
        if res.get("indisponible"):
            out.append({"requete": q, "indisponible": res["indisponible"]})
            continue
        conv = lambda rows: [{"position": r.get("position"), "domaine": _host(r.get("url", "")),  # noqa: E731
                              "url": r.get("url"), "titre": r.get("titre")} for r in rows or []]
        top = conv(res.get("resultats"))
        allr = top + conv(res.get("resultats_suite"))  # jusqu'à la 30e place
        ours = next((t["position"] for t in allr if OUR in t["domaine"]), None)
        comp = {}
        for t in allr:
            if t["domaine"] in names_by_domain and names_by_domain[t["domaine"]] not in comp:
                comp[names_by_domain[t["domaine"]]] = t["position"]
        ads = [{"domaine": _host(a.get("url") or a.get("domaine") or ""), "titre": a.get("titre"),
                "concurrent": names_by_domain.get(_host(a.get("url") or a.get("domaine") or ""))}
               for a in res.get("annonces") or []]
        ai = res.get("reponse_ia_google") or {}
        out.append({"requete": q, "nous": ours, "concurrents": comp, "top10": top, "annonces": ads,
                    "profondeur": res.get("profondeur", 10),
                    "ia_google": {"presente": bool(ai), "sources": ai.get("sources_citees", []),
                                  "nous_cites": any(OUR in s for s in ai.get("sources_citees", []))}})
    return out


def real_competitors(ranks: list[dict], domains: dict[str, dict]) -> list[dict]:
    """Sites qui apparaissent le plus dans le top 10 de nos requêtes (hors annuaires et nous)."""
    listed = {v["domaine"] for v in domains.values() if v.get("domaine")}
    count: Counter = Counter()
    for r in ranks:
        for t in r.get("top10", []):
            d = t["domaine"]
            if d and OUR not in d and not d.startswith(NOT_AGENCIES):
                count[d] += 1
    return [{"domaine": d, "requetes": n, "dans_ta_liste": d in listed} for d, n in count.most_common(8)]


# ---- 3. Leurs nouveautés -------------------------------------------------------------------------

def site_changes(ctx: Context, domains: dict[str, dict], previous: dict) -> dict[str, dict]:
    out = {}
    prev = previous.get("sites", {})
    for name, v in domains.items():
        d = v.get("domaine")
        if not d or not hasattr(ctx.site, "for_site"):
            continue
        reader = ctx.site.for_site(f"https://{d}/")
        try:
            locs = reader.sitemap_urls()
            urls = [u for u in locs if not u.lower().endswith(".xml")]
            for sub in [u for u in locs if u.lower().endswith(".xml")][:5]:  # index de plans de site
                urls += reader.sitemap_urls_from(sub)
            urls = urls[:2000]
        except Exception:  # noqa: BLE001
            urls = []
        got = reader.fetch(f"https://{d}/") if hasattr(reader, "fetch") else None
        home = parse_page(f"https://{d}/", got.html) if got is not None and got.status == 200 and got.html else None
        text = home.text if home else ""
        offer = {"prix": sorted(set(m.strip() for m in PRICE.findall(text)))[:8],
                 "promesses": [p.strip()[:200] for p in PROMISE.findall(text)][:5],
                 "empreinte": hashlib.sha1(text.encode()).hexdigest()[:12] if text else ""}
        old = prev.get(name) or {}
        old_urls = set(old.get("urls", []))
        row = {"domaine": d, "pages": len(urls), "urls": urls, "offre": offer,
               "titre_accueil": home.title if home else ""}
        if old:
            row["nouvelles_pages"] = sorted(set(urls) - old_urls)[:20] if old_urls else []
            row["pages_retirees"] = sorted(old_urls - set(urls))[:20] if urls else []
            oo = old.get("offre", {})
            row["changements_offre"] = (
                [f"prix : {', '.join(oo.get('prix', [])) or 'aucun'} → {', '.join(offer['prix']) or 'aucun'}"]
                if offer["prix"] != oo.get("prix", []) and text else []) + (
                [f"nouvelle promesse : « {p} »" for p in offer["promesses"] if p not in oo.get("promesses", [])]
                if text else [])
        out[name] = row
    return out


# ---- 4. Dans les IA ----------------------------------------------------------------------------------

def ai_losses(ctx: Context, domains: dict[str, dict]) -> list[dict]:
    """Questions du panel où un concurrent est cité et pas nous (dernier relevé)."""
    names = [n for n in domains if not n.count(".")]
    out: dict[str, dict] = {}
    for r in ai_visibility.latest_rows(ctx.db):
        sc = r.get("score") or {}
        if not sc or sc.get("cite"):
            continue
        comps = [c for c in sc.get("concurrents", []) if c in names]
        if comps:
            q = out.setdefault(r["question"], {"question": r["question"], "concurrents": set(), "ia": set()})
            q["concurrents"].update(comps)
            q["ia"].add(r["engine"])
    return [{"question": v["question"], "concurrents": sorted(v["concurrents"]), "ia": sorted(v["ia"])}
            for v in out.values()][:10]


# ---- 5. Trous à combler ---------------------------------------------------------------------------

def gaps(ranks: list[dict]) -> list[dict]:
    out = []
    for r in ranks:
        if r.get("indisponible") or not r.get("concurrents"):
            continue
        if r["nous"] is None or any(p < r["nous"] for p in r["concurrents"].values()):
            best = min(r["concurrents"].items(), key=lambda x: x[1])
            url = next((t["url"] for t in r["top10"] if t["position"] == best[1]), "")
            out.append({"requete": r["requete"], "nous": r["nous"] or "absent du top 30", "devant": best[0],
                        "leur_position": best[1], "leur_page": url})
    return out


def _moves(ranks: list[dict], previous: dict) -> list[dict]:
    prev = {r["requete"]: r for r in previous.get("positions", []) if not r.get("indisponible")}
    out = []
    for r in ranks:
        p = prev.get(r["requete"])
        if not p or r.get("indisponible"):
            continue
        if r["nous"] != p.get("nous"):
            out.append({"requete": r["requete"], "qui": "SEO Scale", "avant": p.get("nous"), "maintenant": r["nous"]})
        for name, pos in r.get("concurrents", {}).items():
            before = p.get("concurrents", {}).get(name)
            if before != pos:
                out.append({"requete": r["requete"], "qui": name, "avant": before, "maintenant": pos})
    return out


def ads_summary(ranks: list[dict]) -> list[dict]:
    """Qui paie des annonces Google sur nos requêtes clés (lu dans les pages déjà achetées, sans surcoût)."""
    by: dict[str, dict] = {}
    for r in ranks:
        for a in r.get("annonces", []) or []:
            if not a["domaine"] or OUR in a["domaine"]:
                continue
            row = by.setdefault(a["domaine"], {"domaine": a["domaine"], "concurrent": a.get("concurrent"),
                                               "requetes": [], "exemple": a.get("titre")})
            if r["requete"] not in row["requetes"]:
                row["requetes"].append(r["requete"])
    return sorted(by.values(), key=lambda x: -len(x["requetes"]))[:10]


def confirm_domain(db, name: str, ok: bool) -> bool:
    """Damien confirme ou refuse un domaine trouvé automatiquement (un clic sur la page Concurrents)."""
    doms = json.loads(db.get_kv(DOMAINS_KEY) or "{}")
    row = doms.get(name)
    if not row or not row.get("domaine"):
        return False
    if ok:
        doms[name] = row | {"source": "confirmé par Damien"}
    else:
        doms[name] = {"domaine": "", "source": "refusé : ajoute la bonne adresse sur « Agence & plan »",
                      "refuses": sorted(set(row.get("refuses", [])) | {row["domaine"]})}
    db.set_kv(DOMAINS_KEY, json.dumps(doms, ensure_ascii=False))
    last = latest(db)
    if last.get("domaines"):
        last["domaines"][name] = doms[name]
        db.set_kv(KEY, json.dumps(last, ensure_ascii=False))
    return True


# ---- Semaine ------------------------------------------------------------------------------------------

def run(ctx: Context, force: bool = False) -> list[str]:
    if not force and not is_due(ctx.db, ctx.today):
        return []
    previous = latest(ctx.db)
    domains = resolve_domains(ctx)
    ranks = rankings(ctx, domains)
    sites = site_changes(ctx, domains, previous)
    data = {
        "jour": ctx.today.isoformat(), "domaines": domains, "positions": ranks,
        "mouvements": _moves(ranks, previous), "vrais_concurrents": real_competitors(ranks, domains),
        "sites": sites, "ia_sans_nous": ai_losses(ctx, domains), "trous": gaps(ranks),
        "annonces": ads_summary(ranks),
    }
    facts = {k: v for k, v in data.items() if k not in ("sites", "positions")} | {
        "positions": [{k: r.get(k) for k in ("requete", "nous", "concurrents", "ia_google", "indisponible")}
                      for r in ranks],
        "nouveautes_sites": {n: {k: s.get(k) for k in ("domaine", "pages", "nouvelles_pages", "pages_retirees",
                                                        "changements_offre", "offre")} for n, s in sites.items()},
        "premiere_semaine": not previous,
    }
    report = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt="Données de la semaine :\n" + json.dumps(
        facts, ensure_ascii=False)[:60000], schema=CompetitorReport, effort="low", max_tokens=6000)
    data["rapport"] = report.model_dump()
    data["semaine_precedente"] = previous.get("jour")
    ctx.db.set_kv(KEY, json.dumps(data, ensure_ascii=False))
    n_new = sum(len(s.get("nouvelles_pages", [])) for s in sites.values())
    return [f"Veille concurrents : {len(ranks)} requête(s) suivie(s), {n_new} nouvelle(s) page(s) chez les "
            f"concurrents" + (", 1 alerte" if report.alerte else "")]


def for_agents(db) -> dict:
    """Résumé pour le Director, l'Analyst et le Content Strategist."""
    d = latest(db)
    if not d:
        return {"disponible": False}
    return {"semaine": d["jour"], "synthese": d.get("rapport", {}).get("synthese"),
            "alerte": d.get("rapport", {}).get("alerte"), "faits": d.get("rapport", {}).get("faits_marquants"),
            "opportunites": d.get("rapport", {}).get("opportunites"), "mouvements": d.get("mouvements", [])[:12],
            "positions": [{k: r.get(k) for k in ("requete", "nous", "concurrents")} for r in d.get("positions", [])
                          if not r.get("indisponible")],
            "trous": d.get("trous", []), "ia_sans_nous": d.get("ia_sans_nous", []),
            "vrais_concurrents": d.get("vrais_concurrents", []), "annonces_google_ads": d.get("annonces", [])}

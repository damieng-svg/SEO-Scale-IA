"""Conversion : transformer les visites en rendez-vous cal.com, puis en cabinets signés.

Chaque jour (gratuit, sans IA) : relevé Microsoft Clarity des dernières 24 h (2 appels sur les 10 autorisés),
cumulé dans la base ; mesure des tests arrivés à J+28.
Chaque semaine :
A. l'entonnoir complet (Google -> visites -> clic « Réserver » -> rendez-vous -> analyse faite -> signé), par page,
   et l'étape qui perd le plus de monde par rapport à des repères ;
B. le diagnostic des pages qui vendent (accueil, étude de cas, contact) et des 2 articles qui amènent le plus de
   visites : texte, capture mobile du premier écran, requêtes Search Console, comportement Clarity ;
C. 2 tests au plus, avec le texte exact avant / après, vérifiés par le code (texte actuel bien présent sur la
   page, aucune fausse urgence ni faux avis, places annoncées vraies) puis par le Legal Reviewer ;
D. la mesure honnête à J+28 (avant / après sur 28 jours, test statistique, « pas concluant » quand les volumes
   sont trop faibles), cumulée dans les apprentissages ;
E. l'après-clic : formulaire cal.com, rendez-vous non honorés ;
F. les objections notées après les analyses perdues, transformées en réponses sur le site ;
G. Clarity : défilement (le bouton est-il vu ?), clics de rage, clics morts, retours rapides, par page et appareil.
Rien n'est modifié sur le site : Damien applique dans Webflow et clique « C'est fait ».
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta
from urllib.parse import urlparse

from .. import leads, tech_crawl
from ..profile import get_profile
from . import legal_reviewer, technical_seo
from .base import Context
from .schemas import ConversionReport

AGENT = "conversion"
KIND = "conversion_test"
KEY = "conversion"
CLARITY_KEY = "clarity_days"
LEARN_KEY = "conversion_learnings"
CLARITY_KEEP_DAYS = 120
TEST_DAYS = 28
MAX_TESTS = 2
# Repères (ordres de grandeur prudents pour un site B2B de niche) : servent à repérer la fuite, pas à juger.
REPERES = {"ctr_google": 0.02, "reserver_par_visite": 0.02, "rdv_par_clic_reserver": 0.5,
           "venus_par_rdv": 0.85, "signes_par_analyse": 0.33}
FAKE_URGENCY = re.compile(
    r"derni[eè]re chance|offre (expire|limit[ée]e)|aujourd'hui seulement|compte [àa] rebours|plus que \d+ ?h|"
    r"dans les \d+ prochaines (heures|minutes)|se termine (ce soir|demain)|vite\s*!|urgent\s*!", re.I)
FAKE_PROOF = re.compile(r"\d[,.]\d\s*/\s*5|\d+(?:[,.]\d)?\s*étoiles|★|\bnote moyenne\b|\d+\s*avis (clients|google)",
                        re.I)
PLACES = re.compile(r"(\d+)\s+places?", re.I)
CMP_MARKERS = ("axeptio", "didomi", "cookiebot", "tarteaucitron", "cookieyes", "onetrust", "complianz", "iubenda",
               "usercentrics", "klaro", "cookiefirst", "termly", "consentmanager", "finsweet")


def _path(url: str) -> str:
    p = urlparse(url if "//" in url else "https://x" + ("" if url.startswith("/") else "/") + url).path or "/"
    return p.rstrip("/") or "/"


def origin_path(value: str) -> str:
    """« contact », « /contact », « accueil » -> chemin du site."""
    v = (value or "").strip().strip("/").lower()
    return "/" if v in ("", "accueil", "home", "index") else "/" + v


def slug_for(url: str) -> str:
    p = _path(url)
    return "accueil" if p == "/" else p.strip("/")


def tagged_link(href: str, url: str) -> str:
    """Lien cal.com marqué avec la page d'origine (paramètres UTM, enregistrés par cal.com)."""
    base = re.sub(r"([?&])utm_(source|content)=[^&#]*&?", r"\1", href).rstrip("?&")
    return base + ("&" if "?" in base else "?") + f"utm_source=site&utm_content={slug_for(url)}"


CAL_HREF = re.compile(r'href=["\']([^"\']*cal\.com[^"\']*)["\']', re.I)


def cta_links(ctx: Context, urls: list[str]) -> list[dict]:
    """Liens cal.com de chaque page : sont-ils marqués avec la page d'origine ? Donne le lien exact à mettre."""
    out = []
    fetch = getattr(ctx.site, "fetch", None)
    if not fetch:
        return out
    for u in urls:
        try:
            got = fetch(u)
        except Exception:  # noqa: BLE001
            got = None
        if got is None or got.status >= 400:
            continue
        hrefs = sorted(set(CAL_HREF.findall(got.html or "")))
        missing = [h for h in hrefs if "utm_content=" not in h]
        out.append({"url": u, "liens_calcom": len(hrefs),
                    "a_marquer": [{"actuel": h, "nouveau": tagged_link(h, u)} for h in missing[:4]],
                    "ok": bool(hrefs) and not missing})
    return out


def latest(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def is_due(db, today: date) -> bool:
    last = latest(db).get("jour")
    return not last or date.fromisoformat(last) <= today - timedelta(days=7)


# ---- G. Clarity : relevé quotidien cumulé ----------------------------------------------------------

def clarity_days(db) -> dict:
    return json.loads(db.get_kv(CLARITY_KEY) or "{}")


def collect_clarity(ctx: Context) -> list[str]:
    cl = getattr(ctx, "clarity", None)
    if cl is None:
        return []
    days = clarity_days(ctx.db)
    key = ctx.today.isoformat()
    if key in days:
        return []
    try:
        pages = cl.insights(("URL", "Device"), 1)
        canaux = cl.insights(("URL", "Channel"), 1)
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Clarity indisponible ({exc})")
        return [f"Clarity : relevé impossible ({str(exc)[:80]})"]
    days[key] = {"pages": pages, "canaux": canaux}
    limit = (ctx.today - timedelta(days=CLARITY_KEEP_DAYS)).isoformat()
    days = {d: v for d, v in days.items() if d >= limit}
    ctx.db.set_kv(CLARITY_KEY, json.dumps(days, ensure_ascii=False))
    return [f"Relevé Clarity ({len(pages)} lignes page × appareil)"]


RATE_KEYS = ("clics_rage", "clics_morts", "retours_rapides", "defilement_excessif", "erreurs_js", "clics_erreur",
             "defilement", "engagement")


def _agg(rows: list[dict]) -> dict:
    n = sum(r.get("sessions") or 0 for r in rows)
    out = {"sessions": round(n)}
    for k in RATE_KEYS:
        vals = [(r[k], r.get("sessions") or 0) for r in rows if r.get(k) is not None]
        if vals:
            w = sum(s for _, s in vals)
            out[k] = round(sum(v * s for v, s in vals) / w, 1) if w else round(sum(v for v, _ in vals) / len(vals), 1)
    return out


def clarity_pages(db, start: date, end: date) -> dict:
    """Par page : sessions et moyennes pondérées sur la période, avec le détail mobile / ordinateur."""
    by_page: dict[str, list[dict]] = {}
    days = 0
    for d, v in clarity_days(db).items():
        if start.isoformat() <= d <= end.isoformat():
            days += 1
            for r in v.get("pages", []):
                by_page.setdefault(_path(r.get("URL") or "/"), []).append(r)
    out = {}
    for p, rows in by_page.items():
        devices: dict[str, list[dict]] = {}
        for r in rows:
            devices.setdefault(r.get("Device") or "?", []).append(r)
        out[p] = _agg(rows) | {"par_appareil": {d: _agg(rs) for d, rs in devices.items()}, "jours": days}
    return dict(sorted(out.items(), key=lambda x: -x[1]["sessions"]))


def consent_check(ctx: Context) -> dict:
    """Clarity est-il installé, et un bandeau de consentement lui transmet-il le choix du visiteur ? (indicatif)"""
    fetch = getattr(ctx.site, "fetch", None)
    if not fetch:
        return {"verifie": False}
    try:
        got = fetch(ctx.settings.site_url)
    except Exception:  # noqa: BLE001
        got = None
    html = (got.html if got is not None and got.status < 400 else "") or ""
    low = html.lower()
    cmp = [m for m in CMP_MARKERS if m in low]
    return {"verifie": bool(html), "clarity_installe": "clarity.ms" in low or "clarity(" in low,
            "bandeau_detecte": cmp, "signal_consentement": "consentv2" in low or "clarity('consent" in low
            or 'clarity("consent' in low,
            "note": "Contrôle du code de la page d'accueil seulement : un bandeau chargé par Google Tag Manager "
                    "n'apparaît pas ici. Vérifie dans Clarity > Settings > Consent que le signal arrive."}


# ---- A. Entonnoir --------------------------------------------------------------------------------

def _rate(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


def funnel(ctx: Context) -> dict:
    from ..sources.gsc import period

    start, end = period(28, today=ctx.today)
    out: dict = {"periode": [start.isoformat(), end.isoformat()], "pages": {}}
    if ctx.gsc is not None:
        try:
            for r in ctx.gsc.query(start, end, ["page"], row_limit=200):
                p = out["pages"].setdefault(_path(r.keys[0]), {})
                p["impressions"] = p.get("impressions", 0) + round(r.impressions)
                p["clics_google"] = p.get("clics_google", 0) + round(r.clicks)
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"Conversion : Search Console indisponible ({exc})")
    ga = None
    if ctx.ga4 is not None and hasattr(ctx.ga4, "funnel"):
        try:
            ga = ctx.ga4.funnel(start, end)
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"Conversion : GA4 indisponible ({exc})")
    for page, v in (ga or {}).items():
        out["pages"].setdefault(_path(page), {}).update(v)
    for p in out["pages"].values():
        p["taux_reserver"] = _rate(p.get("reserver_analyse", 0), p.get("sessions", 0))
    rows = [r for r in leads.list_all(ctx.db, limit=1000) if start.isoformat() <= r["day"] <= end.isoformat()]
    for r in rows:
        if r.get("page_origine"):
            p = out["pages"].setdefault(origin_path(r["page_origine"]), {})
            p["rendez_vous"] = p.get("rendez_vous", 0) + 1
    t = lambda k: sum(p.get(k, 0) for p in out["pages"].values())  # noqa: E731
    analyses = sum(r["statut"] in ("faite", "signe", "perdu") for r in rows)
    absents = sum(r["statut"] == "absent" for r in rows)
    etapes = {
        "impressions_google": t("impressions"), "clics_google": t("clics_google"),
        "visites": t("sessions") if ga is not None else None,
        "clics_reserver": t("reserver_analyse") if ga is not None else None,
        "contacts_whatsapp_tel": t("contact_whatsapp") + t("appel_telephone") if ga is not None else None,
        "rendez_vous": len(rows), "rendez_vous_google_ou_ia": sum(r["source"] in leads.ORGANIC for r in rows),
        "analyses_faites": analyses, "non_venus": absents, "signes": sum(r["statut"] == "signe" for r in rows),
        "rendez_vous_page_connue": sum(bool(r.get("page_origine")) for r in rows),
    }
    taux = {
        "ctr_google": _rate(etapes["clics_google"], etapes["impressions_google"]),
        "reserver_par_visite": _rate(etapes["clics_reserver"] or 0, etapes["visites"] or 0),
        "rdv_par_clic_reserver": _rate(sum(r["canal"] == "cal.com" for r in rows), etapes["clics_reserver"] or 0),
        "venus_par_rdv": _rate(analyses, analyses + absents),
        "signes_par_analyse": _rate(etapes["signes"], analyses),
    }
    mins = {"ctr_google": ("impressions_google", 300), "reserver_par_visite": ("visites", 100),
            "rdv_par_clic_reserver": ("clics_reserver", 20), "venus_par_rdv": ("rendez_vous", 10),
            "signes_par_analyse": ("analyses_faites", 10)}
    reperes = dict(REPERES)
    if get_profile(ctx.db).get("taux_conversion"):  # le vrai taux de Damien sert de repère pour la signature
        reperes["signes_par_analyse"] = float(get_profile(ctx.db)["taux_conversion"])
    ecarts = {k: round(v / reperes[k], 2) for k, v in taux.items()
              if v is not None and reperes[k] and (etapes.get(mins[k][0]) or 0) >= mins[k][1]}
    # Le CTR Google relève des titles (Technical SEO) : la fuite principale se cherche après le clic.
    site = {k: v for k, v in ecarts.items() if k != "ctr_google"}
    fuite = min(site, key=site.get) if site else None
    out |= {"etapes": etapes, "taux": taux, "reperes": reperes, "ecart_au_repere": ecarts,
            "fuite_principale": fuite if fuite and ecarts[fuite] < 1 else None,
            "ga4": ga is not None,
            "note": "Repères = ordres de grandeur prudents, pas des objectifs. Une étape sans assez de volume "
                    "n'est pas jugée. Le taux de clic Google est suivi ici mais traité par les titles (Technical SEO)."}
    return out


def target_pages(ctx: Context, fun: dict) -> list[str]:
    """Pages qui vendent (accueil, étude de cas, contact) + 2 articles qui amènent le plus de visites."""
    snap = technical_seo.latest(ctx.db) or {}
    home = ctx.settings.site_url
    if snap.get("pages"):
        money = tech_crawl.money_pages(snap["pages"], home)
    else:  # pas encore de contrôle technique : pages qui vendent repérées dans le plan du site
        try:
            urls = ctx.site.sitemap_urls()
        except Exception:  # noqa: BLE001
            urls = []
        money = [home] + [u for u in urls if u != home and ("etude-de-cas" in _path(u)
                                                             or _path(u).endswith("/contact"))]
    paths = [_path(u) for u in money]
    arts = sorted(((p, v.get("sessions_google") or v.get("clics_google") or 0) for p, v in fun["pages"].items()
                   if p.startswith("/blog/")), key=lambda x: -x[1])
    paths += [p for p, n in arts[:2] if n and p not in paths]
    base = home.rstrip("/")
    return [base + (p if p != "/" else "/") for p in paths[:5]]


# ---- E. Après le clic ----------------------------------------------------------------------------

def after_click(ctx: Context) -> dict:
    out: dict = {}
    if ctx.calcom is not None and hasattr(ctx.calcom, "event_types"):
        try:
            out["types_rendez_vous"] = ctx.calcom.event_types()
        except Exception as exc:  # noqa: BLE001
            out["types_rendez_vous"] = {"erreur": str(exc)[:200]}
    since = (ctx.today - timedelta(days=90)).isoformat()
    rows = [r for r in leads.list_all(ctx.db, limit=1000) if r["day"] >= since and r["day"] < ctx.today.isoformat()]
    held = [r for r in rows if r["statut"] in ("faite", "signe", "perdu", "absent")]
    out["non_venus_90j"] = sum(r["statut"] == "absent" for r in held)
    out["taux_non_venus"] = _rate(out["non_venus_90j"], len(held))
    out["source_inconnue_90j"] = sum(r["source"] == "inconnue" for r in rows)
    out["objections_90j"] = leads.objections(rows, since)
    out["perdus_sans_raison"] = sum(r["statut"] == "perdu" and not r.get("raison") for r in rows)
    return out


# ---- B/C. Diagnostic et tests --------------------------------------------------------------------

def running_tests(db) -> list[dict]:
    out = []
    for status in ("approved", "applied"):
        for p in db.list_proposals(status=status, kind=KIND, limit=50):
            if not p["payload"].get("mesure"):
                out.append(p)
    return out


def guard(test: dict, page_text: str, profile: dict) -> str:
    """Refus du code : texte actuel introuvable, fausse urgence, faux avis, nombre de places inexact."""
    new = test.get("texte_nouveau", "")
    norm = lambda s: re.sub(r"\s+", " ", (s or "").replace("’", "'")).strip().lower()  # noqa: E731
    if test.get("texte_actuel") and norm(test["texte_actuel"]) not in norm(page_text):
        return "texte actuel introuvable sur la page (emplacement incertain)"
    if FAKE_URGENCY.search(new):
        return "fausse urgence (interdit : pratique commerciale trompeuse)"
    if FAKE_PROOF.search(new):
        return "note ou nombre d'avis affiché : seulement s'il est réel et vérifiable, à ajouter toi-même"
    m = PLACES.search(new)
    if m:
        announced = PLACES.search(profile.get("places_annoncees") or "")
        if not announced or announced.group(1) != m.group(1):
            return f"« {m.group(0)} » ne correspond pas aux places annoncées sur « Agence & plan »"
    return ""


def _page_material(ctx: Context, url: str, fun: dict, clar: dict) -> tuple[dict, tuple | None]:
    info = None
    try:
        info = ctx.site.page(url)
    except Exception:  # noqa: BLE001
        info = None
    queries = []
    if ctx.gsc is not None:
        try:
            from ..sources.gsc import period

            start, end = period(28, today=ctx.today)
            rows = ctx.gsc.query(start, end, ["query", "page"], row_limit=200, filters={"page": url})
            rows = [r for r in rows if _path(r.keys[1]) == _path(url)]
            queries = [{"requete": r.keys[0], "impressions": round(r.impressions), "clics": round(r.clicks)}
                       for r in sorted(rows, key=lambda r: -r.impressions)[:8]]
        except Exception:  # noqa: BLE001
            queries = []
    shot = None
    ps = getattr(ctx, "pagespeed", None)
    if ps is not None and hasattr(ps, "screenshots"):
        try:
            data = ps.screenshots(url).get("premier_ecran") or ""
            if data.startswith("data:"):
                head, b64 = data.split(",", 1)
                shot = (head[5:].split(";")[0] or "image/jpeg", b64)
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"Conversion : capture impossible pour {url} ({exc})")
    p = _path(url)
    return ({"url": url, "title": getattr(info, "title", ""), "h1": getattr(info, "h1", ""),
             "meta": getattr(info, "meta_description", ""), "intertitres": getattr(info, "headings", [])[:15],
             "texte": (getattr(info, "text", "") or "")[:3500], "requetes_google": queries,
             "chiffres_28j": fun["pages"].get(p, {}), "clarity_28j": clar.get(p),
             "capture_mobile": bool(shot)}, shot)


def learnings(db) -> list[dict]:
    return json.loads(db.get_kv(LEARN_KEY) or "[]")


def run(ctx: Context, force: bool = False) -> list[str]:
    if not force and not is_due(ctx.db, ctx.today):
        return []
    profile = get_profile(ctx.db)
    fun = funnel(ctx)
    clar_start = ctx.today - timedelta(days=28)
    clar = clarity_pages(ctx.db, clar_start, ctx.today)
    urls = target_pages(ctx, fun)
    material, images = [], []
    for u in urls:
        m, shot = _page_material(ctx, u, fun, clar)
        material.append(m)
        if shot:
            images.append(shot)
    busy = sorted({_path(p["payload"].get("url", "")) for p in running_tests(ctx.db)})
    after = after_click(ctx)
    after["liens_reservation"] = cta_links(ctx, urls)
    consent = consent_check(ctx) if getattr(ctx, "clarity", None) is not None or clar else {"verifie": False}
    prompt = (
        "## Entonnoir des 28 derniers jours (Search Console, GA4, registre des rendez-vous)\n"
        + json.dumps({k: fun[k] for k in ("etapes", "taux", "reperes", "ecart_au_repere", "fuite_principale",
                                          "ga4", "note")}, ensure_ascii=False)
        + "\n\n## Pages à diagnostiquer (texte réel, requêtes Google de la page, chiffres, comportement Clarity)\n"
        + json.dumps(material, ensure_ascii=False)[:30000]
        + ("\n\nLes images jointes sont les captures mobiles du premier écran, dans l'ordre des pages qui ont "
           "« capture_mobile »: true." if images else "\n\nPas de capture mobile cette semaine.")
        + "\n\n## Clarity (28 jours cumulés ; défilement en %, autres en % de sessions)\n"
        + (json.dumps({p: v for p, v in list(clar.items())[:12]}, ensure_ascii=False) if clar else
           "Clarity non connecté ou pas encore de relevé.")
        + "\n\n## Après le clic (cal.com, rendez-vous non honorés) et objections des analyses perdues\n"
        + json.dumps(after, ensure_ascii=False)[:5000]
        + "\n\n## Faits vrais utilisables (et seulement ceux-là)\n"
        + json.dumps({k: profile.get(k) for k in ("places_annoncees", "panier", "conversions", "notes")},
                     ensure_ascii=False)
        + "\n\n## Pages déjà en test (n'y propose rien : la mesure serait faussée)\n" + json.dumps(busy)
        + "\n\n## Ce que les tests passés ont appris\n" + json.dumps(learnings(ctx.db)[-10:], ensure_ascii=False)
        + "\n\n## Ta tâche\nDiagnostique chaque page point par point, puis propose au plus 2 tests, les plus "
        "rentables, sur la fuite principale d'abord. Le texte actuel doit être copié exactement depuis le texte de la "
        "page. Aucune fausse urgence, aucun faux avis, aucune promesse que l'agence ne tient pas.")
    report = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=ConversionReport,
                                effort="medium", max_tokens=12000, images=images or None).model_dump()
    texts = {_path(m["url"]): m["texte"] for m in material}
    created, refused = [], []
    for t in sorted(report["tests"], key=lambda t: -(t["impact"] * t["confiance"]))[:MAX_TESTS]:
        p = _path(t["url"])
        if p in busy:
            refused.append({"titre": t["titre"], "raison": "page déjà en test"})
            continue
        reason = guard(t, texts.get(p, ""), profile)
        if reason:
            refused.append({"titre": t["titre"], "raison": reason})
            continue
        compliance = legal_reviewer.review(ctx, "texte de conversion (site de l'agence)", {
            "page": t["url"], "texte_actuel": t["texte_actuel"], "texte_nouveau": t["texte_nouveau"]})
        if compliance.get("verdict") == "bloquant":
            refused.append({"titre": t["titre"], "raison": "bloqué par le Legal Reviewer"})
            continue
        pid = ctx.db.add_proposal(
            agent=AGENT, kind=KIND, run_id=ctx.run_id, compliance=compliance,
            dedup_key=f"conversion:{p}:{t['titre'][:50].lower()}",
            title=f"Test conversion : {t['titre']}", summary=f"{t['hypothese']} · {min(t['minutes'], 30)} min",
            payload=t | {"minutes": min(t["minutes"], 30), "chemin": p,
                         "base": {"ga4": fun["pages"].get(p, {}), "clarity": clar.get(p)}})
        if pid:
            created.append(pid)
            busy.append(p)
    data = {"jour": ctx.today.isoformat(), "entonnoir": fun, "clarity": clar, "consentement": consent,
            "apres_clic": after, "pages": [{k: m[k] for k in ("url", "requetes_google", "chiffres_28j",
                                                                 "clarity_28j", "capture_mobile")} for m in material],
            "rapport": report, "refuses": refused, "propositions": created}
    ctx.db.set_kv(KEY, json.dumps(data, ensure_ascii=False))
    return [f"Conversion : {len(created)} test(s) proposé(s)" + (f", {len(refused)} écarté(s)" if refused else "")]


# ---- D. Mesure honnête ---------------------------------------------------------------------------

def verdict(before: tuple[int, int], after: tuple[int, int],
            control: tuple[tuple[int, int], tuple[int, int]] | None = None) -> dict:
    """Test de deux proportions, corrigé par l'évolution du reste du site sur les mêmes périodes (saison,
    vacances, mise à jour Google). Trop peu de données = « pas concluant », jamais de victoire criée trop tôt."""
    (c1, n1), (c2, n2) = before, after
    r1, r2 = _rate(c1, n1), _rate(c2, n2)
    base = {"avant": {"conversions": c1, "visites": n1, "taux": r1}, "apres": {"conversions": c2, "visites": n2,
                                                                             "taux": r2}}
    k = 1.0
    if control:
        (cc1, cn1), (cc2, cn2) = control
        rc1, rc2 = _rate(cc1, cn1), _rate(cc2, cn2)
        if rc1 and rc2 is not None and cn1 >= 100 and cn2 >= 100 and cc1 + cc2 >= 10:
            k = rc2 / rc1  # ce que la page aurait fait sans le test, si elle avait suivi le reste du site
            base["reste_du_site"] = {"avant": rc1, "apres": rc2, "evolution": round(k - 1, 3)}
        else:
            base["reste_du_site"] = {"avant": rc1, "apres": rc2, "evolution": None,
                                     "note": "Reste du site trop peu actif pour servir de comparaison."}
    if n1 < 100 or n2 < 100 or c1 + c2 < 10:
        return base | {"verdict": "pas_concluant", "explication": "Trop peu de visites ou de clics pour conclure : "
                       "l'écart peut venir du hasard. Le test reste en place et compte comme indice."}
    expected = r1 * k  # taux attendu après, sans effet du test
    base["taux_attendu_sans_test"] = round(expected, 4)
    p = (c1 + c2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)) or 1e-9
    z = (r2 - expected) / se
    effet = round(r2 / expected - 1, 3) if expected else None
    base["effet_net"] = effet
    saison = (" Le reste du site a évolué de " + f"{(k - 1) * 100:+.0f} %" + " sur la même période : c'est déduit.") \
        if k != 1.0 else ""
    if abs(z) < 1.96:
        return base | {"verdict": "pas_de_difference", "z": round(z, 2),
                       "explication": "Pas de différence prouvée (moins de 95 % de certitude)." + saison}
    return base | {"verdict": "amelioration" if z > 0 else "degradation", "z": round(z, 2),
                   "explication": "Différence significative (95 %)." + saison
                   + (" Pense à revenir au texte d'avant." if z < 0 else "")}


def measure(ctx: Context) -> list[str]:
    done = []
    lag = 2  # GA4 consolide ses chiffres en 24 à 48 h
    for p in ctx.db.list_proposals(status="applied", kind=KIND, limit=50):
        d = p["payload"]
        if d.get("mesure") or not p.get("applied_at"):
            continue
        applied = date.fromisoformat(p["applied_at"][:10])
        if ctx.today - timedelta(days=lag) < applied + timedelta(days=TEST_DAYS):
            continue
        b0, b1 = applied - timedelta(days=TEST_DAYS), applied - timedelta(days=1)
        a0, a1 = applied + timedelta(days=1), applied + timedelta(days=TEST_DAYS)
        path = d.get("chemin") or _path(d.get("url", ""))
        res: dict = {"jour": ctx.today.isoformat(), "periodes": [[b0.isoformat(), b1.isoformat()],
                                                                 [a0.isoformat(), a1.isoformat()]]}
        if ctx.ga4 is not None and hasattr(ctx.ga4, "funnel"):
            try:
                fb, fa = ctx.ga4.funnel(b0, b1), ctx.ga4.funnel(a0, a1)
                pick = lambda f: next((v for k, v in f.items() if _path(k) == path), {})  # noqa: E731
                rest = lambda f: (sum(v.get("reserver_analyse", 0) for k, v in f.items() if _path(k) != path),  # noqa: E731
                                  sum(v.get("sessions", 0) for k, v in f.items() if _path(k) != path))
                bf, af = pick(fb), pick(fa)
                res["clic_reserver"] = verdict((bf.get("reserver_analyse", 0), bf.get("sessions", 0)),
                                               (af.get("reserver_analyse", 0), af.get("sessions", 0)),
                                               control=(rest(fb), rest(fa)))
            except Exception as exc:  # noqa: BLE001
                res["clic_reserver"] = {"verdict": "indisponible", "explication": str(exc)[:200]}
        cb, ca = clarity_pages(ctx.db, b0, b1).get(path), clarity_pages(ctx.db, a0, a1).get(path)
        if cb and ca:
            res["clarity"] = {"avant": {k: cb.get(k) for k in ("sessions", "defilement", "clics_rage",
                                                                 "clics_morts", "retours_rapides")},
                              "apres": {k: ca.get(k) for k in ("sessions", "defilement", "clics_rage",
                                                                "clics_morts", "retours_rapides")}}
        rdv = lambda s, e: sum(s.isoformat() <= r["day"] <= e.isoformat()  # noqa: E731
                               for r in leads.list_all(ctx.db, limit=1000))
        res["rendez_vous_site"] = {"avant": rdv(b0, b1), "apres": rdv(a0, a1),
                                   "note": "Tout le site : d'autres causes jouent (saison, articles, autorité)."}
        ctx.db.update_payload(p["id"], d | {"mesure": res})
        v = (res.get("clic_reserver") or {}).get("verdict", "sans_ga4")
        items = learnings(ctx.db) + [{"jour": ctx.today.isoformat(), "page": path, "test": d.get("titre"),
                                      "indicateur": d.get("indicateur"), "resultat": v}]
        ctx.db.set_kv(LEARN_KEY, json.dumps(items[-40:], ensure_ascii=False))
        done.append(f"Test « {d.get('titre')} » mesuré à J+28 : {v.replace('_', ' ')}")
    return done


def daily(ctx: Context) -> list[str]:
    return collect_clarity(ctx) + measure(ctx)


def for_agents(db) -> dict:
    d = latest(db)
    if not d:
        return {"disponible": False}
    f = d["entonnoir"]
    return {"semaine": d["jour"], "synthese": d["rapport"].get("synthese"), "etapes": f.get("etapes"),
            "taux": f.get("taux"), "fuite_principale": f.get("fuite_principale"),
            "tests_en_cours": [p["title"] for p in running_tests(db)],
            "apprentissages": learnings(db)[-5:], "objections": d["apres_clic"].get("objections_90j")}

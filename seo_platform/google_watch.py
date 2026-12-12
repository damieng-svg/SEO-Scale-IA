"""Veille hebdomadaire des mises à jour de Google.

- Tableau de bord de l'état de la recherche Google (flux Atom) : dates des core updates et mises à jour anti-spam,
  données aux SEO Analyst et Director pour expliquer une variation de trafic.
- Blog Google Search Central (flux RSS) : chaque billet qui touche au contenu est lu par une IA (effort bas,
  3 au plus par semaine) ; si Google change une règle, une carte « Règles Google » propose à Damien de l'ajouter
  au référentiel que suivent le Content Strategist, le Content Writer et le Relecteur Google.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from email.utils import parsedate_to_datetime

BLOG_FEED = "https://developers.google.com/search/blog/feed.xml"
STATUS_FEED = "https://status.search.google.com/en/feed.atom"
KEY = "google_watch"
MAX_READS = 3
CONTENT_HINTS = ("content", "helpful", "quality", "spam", "core update", "ai ", "ai-", "generative", "title",
                 "snippet", "e-e-a-t", "ranking", "review", "search console", "structured data", "people-first")
RANKING_HINTS = ("core update", "spam update", "ranking", "reviews update", "helpful content")


def _get(url: str) -> str:
    import httpx

    r = httpx.get(url, timeout=30, follow_redirects=True, headers={"User-Agent": "SEO-Scale-IA veille"})
    r.raise_for_status()
    return r.text


def _text(el, tag: str, ns: dict | None = None) -> str:
    x = el.find(tag, ns or {})
    return (x.text or "").strip() if x is not None and x.text else ""


def parse_blog(xml: str) -> list[dict]:
    root = ET.fromstring(xml)
    out = []
    for it in root.iter("item"):
        try:
            d = parsedate_to_datetime(_text(it, "pubDate")).date().isoformat()
        except Exception:  # noqa: BLE001
            d = ""
        body = _text(it, "{http://purl.org/rss/1.0/modules/content/}encoded") or _text(it, "description")
        out.append({"titre": _text(it, "title"), "lien": _text(it, "link"), "date": d,
                    "texte": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()[:6000]})
    return out


def parse_status(xml: str) -> list[dict]:
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml)
    out = []
    for e in root.findall("a:entry", ns):
        title = _text(e, "a:title", ns)
        if not any(h in title.lower() for h in RANKING_HINTS):
            continue
        link = e.find("a:link", ns)
        content = re.sub(r"<[^>]+>", " ", _text(e, "a:content", ns) or _text(e, "a:summary", ns))
        out.append({"titre": title, "date": _text(e, "a:updated", ns)[:10],
                    "lien": link.get("href") if link is not None else "",
                    "detail": re.sub(r"\s+", " ", content).strip()[:400]})
    return out


def _due(state: dict, today: date) -> bool:
    return not state.get("jour") or date.fromisoformat(state["jour"]) <= today - timedelta(days=7)


def collect(ctx) -> list[str]:
    get = getattr(ctx, "google_feeds", None)
    state = json.loads(ctx.db.get_kv(KEY) or "{}")
    if get is None or not _due(state, ctx.today):
        return []
    done = []
    try:
        state["mises_a_jour_classement"] = parse_status(get(STATUS_FEED))[:12]
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Veille Google : tableau d'état illisible ({exc})")
    try:
        posts = parse_blog(get(BLOG_FEED))
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Veille Google : blog illisible ({exc})")
        posts = []
    seen = set(state.get("vus", []))
    first = not state.get("jour")
    recent = (ctx.today - timedelta(days=30)).isoformat()
    new = [p for p in posts if p["lien"] and p["lien"] not in seen and (not first or p["date"] >= recent)]
    reads = 0
    billets = state.get("billets", [])
    for p in new:
        relevant = any(h in (p["titre"] + " " + p["texte"][:600]).lower() for h in CONTENT_HINTS)
        entry = {k: p[k] for k in ("titre", "lien", "date")} | {"lu": False}
        if relevant and reads < MAX_READS:
            reads += 1
            entry |= _read(ctx, p)
        billets.insert(0, entry)
    state |= {"jour": ctx.today.isoformat(), "vus": list(seen | {p["lien"] for p in posts})[-300:],
              "billets": sorted(billets, key=lambda b: b.get("date", ""), reverse=True)[:20]}
    ctx.db.set_kv(KEY, json.dumps(state, ensure_ascii=False))
    if new:
        done.append(f"Veille Google : {len(new)} nouvelle(s) annonce(s), {reads} lue(s)")
    return done


def full_text(ctx, post: dict) -> str:
    """Texte complet du billet (la page elle-même), le flux RSS ne donnant souvent qu'un extrait."""
    from .article_tools import main_content

    get = getattr(ctx, "google_feeds", None)
    if get is None or not post.get("lien"):
        return ""
    try:
        html = get(post["lien"])
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Veille Google : billet illisible ({exc})")
        return ""
    for marker in ('class="devsite-article-body', "<article"):
        i = html.find(marker)
        if i > 0:
            html = html[html.rfind("<", 0, i):]
            break
    return main_content(html, 40000)


def _read(ctx, post: dict, existing: int | None = None) -> dict:
    from . import google_rules
    from .agents.schemas import GuidelineWatch

    texte = full_text(ctx, post)
    complet = len(texte) > len(post.get("texte", ""))
    annonce = {k: post.get(k) for k in ("titre", "lien", "date")} | {
        "texte": texte if complet else post.get("texte", ""),
        "texte_complet": complet}
    out = ctx.llm.structured(
        system=ctx.system_prompt("google_reviewer"),
        prompt=("Annonce de Google Search Central, lue en entier. Suis la méthode « Veille » de tes consignes :\n"
                "1. `recommandations` : liste TOUS les conseils de l'annonce, un par un, sans en oublier aucun.\n"
                "2. `nouvelles_regles` : règles de contenu concrètes et vérifiables qui ne sont PAS déjà dans le "
                "référentiel ci-dessous (brief, article, title, meta, images, IA de Google).\n"
                "3. `actions_site` : ce que seo-avocat.fr doit faire sur son site ou ses comptes (bouton, script, "
                "profil, Search Console…), avec les étapes précises.\n"
                "Si l'annonce ne concerne pas seo-avocat.fr, pertinent = false et listes vides (sauf "
                "recommandations).\n\n"
                + google_rules.for_prompt(ctx.db) + "\n\n## Annonce\n" + json.dumps(annonce, ensure_ascii=False)),
        schema=GuidelineWatch, effort="medium", max_tokens=12000)
    res = {"lu": True, "pertinent": out.pertinent, "resume": out.resume, "texte_complet": complet}
    if not out.pertinent:
        return res
    actions = _site_actions(ctx, post, out.actions_site)
    payload = {"annonce": post["titre"], "lien": post["lien"], "date": post["date"], "texte_complet": complet,
               "recommandations": [r.model_dump() for r in out.recommandations],
               "regles": [r.model_dump() | {"source": r.source or post["lien"]} for r in out.nouvelles_regles],
               "actions": actions}
    if existing:
        p = ctx.db.get_proposal(existing)
        ctx.db.update_payload(existing, p["payload"] | payload | {"relu_le": ctx.today.isoformat()})
        res["proposition"] = existing
    elif (payload["regles"] or actions or payload["recommandations"]) and \
            not ctx.db.has_open_dedup(f"google:{post['lien']}"):
        res["proposition"] = ctx.db.add_proposal(
            agent="google_reviewer", kind="google_rules", run_id=ctx.run_id, dedup_key=f"google:{post['lien']}",
            title=f"Règles Google : {post['titre']}", summary=out.resume, payload=payload)
    return res


def _site_actions(ctx, post: dict, actions) -> list[dict]:
    """Chaque action sur le site devient une carte « action » validable (et faisable par l'agent Webflow)."""
    from .analysis import normalize

    out = []
    for a in actions:
        key = "google-action:" + normalize(a.titre)[:80]
        pid = None
        if not ctx.db.has_open_dedup(key):
            pid = ctx.db.add_proposal(
                agent="google_reviewer", kind="owner_action", run_id=ctx.run_id, dedup_key=key, title=a.titre,
                summary=a.pourquoi,
                payload={"url": a.url if a.url.startswith("http") else "", "etapes": a.etapes,
                         "minutes_action": a.minutes, "source": post["lien"], "annonce": post["titre"],
                         "pourquoi": a.pourquoi})
        out.append(a.model_dump() | {"proposition": pid})
    return out


def reread(ctx, pid: int) -> str:
    """Relit en entier l'annonce d'une carte « Règles Google » (bouton sur la carte)."""
    p = ctx.db.get_proposal(pid)
    d = p["payload"]
    post = {"titre": d.get("annonce", ""), "lien": d.get("lien", ""), "date": d.get("date", ""), "texte": ""}
    open_ = p["status"] == "pending"
    if not open_:  # déjà décidée : on garde la décision, les nouveautés arrivent dans une carte à part
        ctx.db.update_payload(pid, d | {"relu_le": ctx.today.isoformat()})
    res = _read(ctx, post, existing=pid if open_ else None)
    if not res.get("texte_complet"):
        return "Annonce relue, mais la page de Google n'a pas pu être lue en entier (extrait du flux seulement)."
    n = len([a for a in (ctx.db.get_proposal(res["proposition"])["payload"].get("actions", [])
                         if res.get("proposition") else []) if a.get("proposition")])
    return f"Annonce relue en entier : {n} action(s) sur le site proposée(s) dans ta file de validation."


def latest(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def for_agents(db) -> dict:
    s = latest(db)
    return {"mises_a_jour_classement_recentes": s.get("mises_a_jour_classement", [])[:6],
            "annonces_google_recentes": [{k: b.get(k) for k in ("date", "titre", "resume")}
                                         for b in s.get("billets", [])[:5] if b.get("lu")]}

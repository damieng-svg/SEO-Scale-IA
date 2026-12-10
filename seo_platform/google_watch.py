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


def _read(ctx, post: dict) -> dict:
    from . import google_rules
    from .agents.schemas import GuidelineWatch

    out = ctx.llm.structured(
        system=ctx.system_prompt("google_reviewer"),
        prompt=("Annonce de Google Search Central. Dis si elle change la façon dont seo-avocat.fr doit produire ses "
                "contenus (brief, article, title, meta, images, IA de Google). Si oui, propose des règles concrètes "
                "et vérifiables qui ne sont PAS déjà dans le référentiel ci-dessous. Sinon, aucune règle.\n\n"
                + google_rules.for_prompt(ctx.db) + "\n\n## Annonce\n" + json.dumps(post, ensure_ascii=False)),
        schema=GuidelineWatch, effort="low", max_tokens=6000)
    res = {"lu": True, "pertinent": out.pertinent, "resume": out.resume}
    if out.pertinent and out.nouvelles_regles and not ctx.db.has_open_dedup(f"google:{post['lien']}"):
        regles = [r.model_dump() | {"source": r.source or post["lien"]} for r in out.nouvelles_regles]
        pid = ctx.db.add_proposal(
            agent="google_reviewer", kind="google_rules", run_id=ctx.run_id, dedup_key=f"google:{post['lien']}",
            title=f"Règles Google : {post['titre']}", summary=out.resume,
            payload={"annonce": post["titre"], "lien": post["lien"], "date": post["date"], "regles": regles})
        res["proposition"] = pid
    return res


def latest(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def for_agents(db) -> dict:
    s = latest(db)
    return {"mises_a_jour_classement_recentes": s.get("mises_a_jour_classement", [])[:6],
            "annonces_google_recentes": [{k: b.get(k) for k in ("date", "titre", "resume")}
                                         for b in s.get("billets", [])[:5] if b.get("lu")]}

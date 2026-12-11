"""Corrections techniques que l'API Webflow sait faire seule, regroupées en une carte par jour.

Balises (title, meta description, Open Graph) et textes alternatifs : l'IA rédige, Damien valide en un clic
(il peut décocher une ligne), la plateforme écrit dans Webflow, puis il publie d'un clic depuis le tableau de bord.
Le reste (H1, liens dans le texte, boutons, images lourdes, noindex...) reste en cartes « à faire »
et passe par la séance Designer hebdomadaire.
"""
from __future__ import annotations

import json
from datetime import timedelta
from urllib.parse import urlparse

from .. import tech_crawl
from ..db import APPLIED, APPROVED, PENDING, REVISION
from .base import Context
from .legal_reviewer import review
from .schemas import TagFixes

AGENT = "technical_seo"
KIND = "tech_bundle"
TAG_CODES = ("title_absent", "title_trop_long", "title_duplique", "meta_absente", "meta_trop_longue",
             "meta_dupliquee", "og_absent")
API_CODES = TAG_CODES + ("alt_manquant",)
MAX_PAGES = 8
ATTEMPTS_KEY = "tech_api_tentatives"  # (code|url) -> nombre de corrections appliquées par l'API


def api_codes(ctx: Context) -> tuple[str, ...]:
    """Codes traités par la carte groupée (seulement si Webflow est connecté)."""
    return API_CODES if ctx.settings.webflow_enabled else ()


def _attempts(ctx: Context) -> dict:
    return json.loads(ctx.db.get_kv(ATTEMPTS_KEY) or "{}")


def _busy_targets(ctx: Context) -> set[str]:
    """Pages/images déjà dans une carte groupée ouverte, ou refusées il y a moins de 30 jours."""
    from ..publisher import pending_publish

    out: set[str] = set()
    unpublished = {i["id"] for i in pending_publish(ctx.db)}
    since = (ctx.today - timedelta(days=30)).isoformat()
    for p in ctx.db.list_proposals(kind=KIND, limit=60):
        if p["status"] in (PENDING, APPROVED, REVISION) or p["id"] in unpublished or (
                p["status"] == "rejected" and (p.get("decided_at") or p["created_at"]) >= since):
            out |= {it.get("url") or it.get("src") for it in p["payload"].get("items", [])}
    return out


def handled_by_api(ctx: Context, issue: dict, snap: dict | None = None) -> bool:
    """Vrai si ce problème passe par la carte groupée (et donc pas par une carte « à faire à la main »).
    Après deux corrections par l'API sans effet, il repasse à la main."""
    if issue["code"] not in api_codes(ctx):
        return False
    if issue["code"] == "og_absent" and ((snap or {}).get("pages", {}).get(issue["url"], {}).get("og_titre")):
        return False  # seule l'image Open Graph manque
    return _attempts(ctx).get(f"{issue['code']}|{issue['url']}", 0) < 2


def _tag_items(ctx: Context, snap: dict, issues: list[dict], busy: set[str], feedback: str = "") -> list[dict]:
    by_page: dict[str, list[str]] = {}
    for i in issues:
        if i["code"] == "og_absent" and snap["pages"].get(i["url"], {}).get("og_titre"):
            continue  # seule l'image Open Graph manque : l'API ne sait pas la poser
        if i["code"] in TAG_CODES and i["url"] not in busy:
            by_page.setdefault(i["url"], []).append(i["code"])
    pages = list(by_page.items())[:MAX_PAGES]
    if not pages:
        return []
    info = snap["pages"]
    titles = {u: (p.get("title") or "") for u, p in info.items()}
    need_llm = [(u, c) for u, c in pages if set(c) - {"og_absent"}]
    fixes: dict[str, dict] = {}
    if need_llm:
        queries = _top_queries(ctx, [u for u, _ in need_llm])
        prompt = (
            "Corrige les balises de ces pages du site seo-avocat.fr (agence SEO réservée aux avocats). Pour chaque "
            f"page : title de {tech_crawl.TITLE_MAX} caractères maximum et meta description de "
            f"{tech_crawl.META_MAX} caractères maximum, uniques sur tout le site, qui reprennent la requête principale "
            "de la page et donnent envie de cliquer, sans promesse invérifiable. Garde ce qui marche déjà dans "
            "l'existant : ne réécris que ce qu'il faut pour régler le problème.\n\n"
            + "\n".join(json.dumps({"url": u, "problemes": [tech_crawl.ISSUES[c][1] for c in codes],
                                     "title_actuel": info.get(u, {}).get("title", ""),
                                     "meta_actuelle": info.get(u, {}).get("meta", ""),
                                     "requetes_google": queries.get(u, [])}, ensure_ascii=False)
                         for u, codes in need_llm)
            + "\n\nTitles des autres pages (à ne pas dupliquer) : "
            + json.dumps([t for u, t in titles.items() if u not in dict(need_llm)][:40], ensure_ascii=False)
            + (f"\n\nRetour de Damien sur ta proposition précédente, à appliquer : {feedback}" if feedback else "")
            + _lessons(ctx.db))
        out = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=TagFixes, effort="medium",
                                 max_tokens=6000)
        fixes = {f.url: f.model_dump() for f in out.pages}
    items = []
    for u, codes in pages:
        cur = info.get(u, {})
        f = fixes.get(u)
        new_title = (f or {}).get("title") or cur.get("title", "")
        new_meta = (f or {}).get("meta_description") or cur.get("meta", "")
        if set(codes) - {"og_absent"} and not f:
            continue  # l'IA n'a rien rendu pour cette page
        alerts = [m for cond, m in (
            (len(new_title) > tech_crawl.TITLE_MAX, f"Title de {len(new_title)} caractères"),
            (len(new_meta) > tech_crawl.META_MAX, f"Meta de {len(new_meta)} caractères"),
            (not new_title.strip(), "Title vide"),
            (any(new_title == t for v, t in titles.items() if v != u), "Title identique à une autre page"),
        ) if cond]
        if alerts and f:
            continue  # on ne propose pas une correction qui recrée le problème
        items.append({
            "type": "balises", "url": u, "path": urlparse(u).path or "/", "codes": codes,
            "problemes": [tech_crawl.ISSUES[c][1] for c in codes],
            "avant": {"title": cur.get("title", ""), "meta": cur.get("meta", "")},
            "title": new_title, "meta_description": new_meta,
            "og": "og_absent" in codes or bool(f),  # l'Open Graph suit le title et la meta
            "pourquoi": (f or {}).get("pourquoi") or "Titre et description de partage (LinkedIn) repris du title et de la meta.",
        })
    return items


def _top_queries(ctx: Context, urls: list[str]) -> dict[str, list[str]]:
    if ctx.gsc is None:
        return {}
    from ..sources.gsc import period

    start, end = period(28, today=ctx.today)
    out: dict[str, list[tuple[int, str]]] = {}
    norm = {tech_crawl._norm(u).rstrip("/"): u for u in urls}
    try:
        rows = ctx.gsc.query(start, end, ["query", "page"], 2000)
    except Exception:
        return {}
    for r in rows:
        u = norm.get(tech_crawl._norm(r.keys[1]).rstrip("/"))
        if u:
            out.setdefault(u, []).append((r.impressions, r.keys[0]))
    return {u: [q for _, q in sorted(v, reverse=True)[:5]] for u, v in out.items()}


def _alt_items(ctx: Context, issues: list[dict], busy: set[str]) -> list[dict]:
    from .technical_seo import alt_suggestions

    pages = [{"url": i["url"], "srcs": [s for s in i.get("srcs", []) if s not in busy]}
             for i in issues if i["code"] == "alt_manquant"]
    pages = [p for p in pages if p["srcs"]]
    return [{"type": "alt"} | a for a in alt_suggestions(ctx, pages)] if pages else []


def propose(ctx: Context, snap: dict, feedback: str = "", parent: dict | None = None,
            force: bool = False) -> int | None:
    """Une carte par jour avec tout ce que l'API sait corriger."""
    if not ctx.settings.webflow_enabled:
        return None
    if parent is None and not force and any(p["created_at"][:10] == ctx.today.isoformat() or p["status"] == PENDING
                              for p in ctx.db.list_proposals(kind=KIND, status=[PENDING, REVISION], limit=5)):
        return None
    att = _attempts(ctx)
    issues = [i for i in snap["issues"] if i["code"] in API_CODES and att.get(f"{i['code']}|{i['url']}", 0) < 2]
    busy = set() if parent else _busy_targets(ctx)
    items = _tag_items(ctx, snap, issues, busy, feedback) + _alt_items(ctx, issues, busy)
    if not items:
        return None
    tags = [it for it in items if it["type"] == "balises"]
    compliance = review(ctx, "balises title, meta description et textes alternatifs", {
        "balises": [{k: it[k] for k in ("url", "title", "meta_description")} for it in tags],
        "textes_alternatifs": [it["alt"] for it in items if it["type"] == "alt" and it.get("alt")]}) if tags else None
    n_alt = len(items) - len(tags)
    parts = ([f"{len(tags)} page(s) : balises"] if tags else []) + ([f"{n_alt} image(s) : texte alternatif"] if n_alt else [])
    pid = ctx.db.add_proposal(
        agent=AGENT, kind=KIND, run_id=ctx.run_id, dedup_key=f"bundle:{ctx.today.isoformat()}",
        title="Corrections techniques automatiques" + (" (v. corrigée)" if parent else ""),
        summary=" · ".join(parts) + ". Écrit dans Webflow dès que tu valides.",
        payload={"items": items, "minutes": 2}, compliance=compliance, parent_id=parent["id"] if parent else None)
    ctx.log(f"Technical SEO : carte groupée #{pid} ({len(items)} correction(s) par l'API)")
    return pid


def revise(ctx: Context, old: dict) -> int | None:
    from .technical_seo import latest
    from ..db import SUPERSEDED

    snap = latest(ctx.db)
    if not snap:
        return None
    pid = propose(ctx, snap, feedback=old.get("feedback") or "", parent=old)
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def record_attempts(db, items: list[dict]) -> None:
    att = json.loads(db.get_kv(ATTEMPTS_KEY) or "{}")
    for it in items:
        for code in it.get("codes") or (["alt_manquant"] if it["type"] == "alt" else []):
            k = f"{code}|{it.get('url') or it.get('page')}"
            att[k] = att.get(k, 0) + 1
    db.set_kv(ATTEMPTS_KEY, json.dumps(att, ensure_ascii=False))


def convert_now(ctx: Context) -> tuple[int | None, str]:
    """Bouton « Corriger via l'API Webflow » : les cartes « à la main » que l'API sait faire sont remplacées
    tout de suite par une carte groupée (sans attendre le passage de demain)."""
    from ..db import SUPERSEDED
    from .technical_seo import latest

    if not ctx.settings.webflow_enabled:
        return None, "Webflow n'est pas connecté : ajoute WEBFLOW_TOKEN dans Railway."
    open_bundle = ctx.db.list_proposals(kind=KIND, status=PENDING, limit=1)
    if open_bundle:
        return open_bundle[0]["id"], "Une carte groupée attend déjà ta validation."
    snap = latest(ctx.db)
    if not snap:
        return None, "Pas encore de contrôle technique : lance les agents une fois."
    replaced = 0
    for p in ctx.db.list_proposals(status=[PENDING, APPROVED], kind="tech_fix", limit=200):
        code = p["payload"].get("code")
        if code and all(handled_by_api(ctx, {"code": code, "url": pg["url"]}, snap) for pg in p["payload"].get("pages", [])):
            ctx.db.set_status(p["id"], SUPERSEDED, apply_result="Remplacée par la carte « Corrections techniques "
                                                               "automatiques » (faite par l'API Webflow).")
            replaced += 1
    pid = propose(ctx, snap, force=True)
    if not pid:
        return None, (f"{replaced} carte(s) remplacée(s), mais rien à corriger par l'API aujourd'hui."
                      if replaced else "Rien que l'API sache corriger dans le dernier contrôle.")
    return pid, f"{replaced} carte(s) « à la main » remplacée(s) par une seule carte à valider."


# ---- Revue ligne par ligne par Damien -------------------------------------------------------------

REFUS_KEY = "tech_api_refus"  # désaccords motivés de Damien, relus par l'IA avant la carte suivante


def refusals(db) -> list[dict]:
    return json.loads(db.get_kv(REFUS_KEY) or "[]")


def apply_review(db, pid: int, keep: set[int], form: dict, today: str) -> None:
    """Applique les textes modifiés à la main et note les lignes écartées avec leur raison."""
    p = db.get_proposal(pid)
    items, refus = p["payload"].get("items", []), refusals(db)
    for i, it in enumerate(items):
        if it["type"] == "balises":
            for field, name in (("title", f"title_{i}"), ("meta_description", f"meta_{i}")):
                v = (form.get(name) or "").strip()
                if v and v != it[field]:
                    it.setdefault("modifie_par_damien", {})[field] = {"ia": it[field], "damien": v}
                    it[field] = v
        elif it["type"] == "alt":
            v = (form.get(f"alt_{i}") or "").strip()
            if v and v != it.get("alt"):
                it.setdefault("modifie_par_damien", {})["alt"] = {"ia": it.get("alt", ""), "damien": v}
                it["alt"], it["decorative"] = v, False
        reason = (form.get(f"raison_{i}") or "").strip()
        if i not in keep and reason:
            it["refus"] = reason
            refus.append({"date": today, "type": it["type"], "cible": it.get("url") or it.get("src"),
                          "propose": it.get("title") or it.get("alt") or "", "raison": reason})
    db.set_kv(REFUS_KEY, json.dumps(refus[-40:], ensure_ascii=False))
    db.update_payload(pid, p["payload"] | {"items": items, "exclus": [i for i in range(len(items)) if i not in keep]})


def _lessons(db) -> str:
    """Ce que Damien a corrigé ou refusé : relu par l'IA avant de rédiger les balises suivantes."""
    lines = [f"- {r['date']} refusé « {r['propose']} » ({r['cible']}) : {r['raison']}" for r in refusals(db)[-12:]]
    for p in db.list_proposals(kind=KIND, status=["applied", "approved"], limit=10):
        for it in p["payload"].get("items", []):
            for f, ch in (it.get("modifie_par_damien") or {}).items():
                lines.append(f"- {f} réécrit par Damien : « {ch['ia']} » → « {ch['damien']} »")
    return ("\n\nCe que Damien a corrigé ou refusé sur tes propositions précédentes (suis ses préférences) :\n"
            + "\n".join(lines[-20:])) if lines else ""

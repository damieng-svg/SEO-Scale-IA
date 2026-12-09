"""Technical SEO : titles / metas des pages sous-performantes et audit des pages."""
from __future__ import annotations

import json
from collections import Counter

from ..analysis import Analysis
from ..db import SUPERSEDED
from .base import Context
from .legal_reviewer import review
from .schemas import MetaProposal, TechAudit

AGENT = "technical_seo"
TITLE_MAX, META_MAX = 60, 155


def _meta_payload(page: dict, info, proposal: MetaProposal) -> dict:
    return {
        "url": page["page"],
        "path": page["path"],
        "requete_cible": proposal.requete_cible,
        "ancien_title": info.title if info else "",
        "ancienne_meta": info.meta_description if info else "",
        "title": proposal.title,
        "meta_description": proposal.meta_description,
        "justification": proposal.justification,
        "donnees": {k: page[k] for k in ("clicks", "impressions", "ctr", "position", "expected_ctr") if k in page},
        "alertes_longueur": [
            msg for cond, msg in (
                (len(proposal.title) > TITLE_MAX, f"Title de {len(proposal.title)} caractères (> {TITLE_MAX})"),
                (len(proposal.meta_description) > META_MAX,
                 f"Meta de {len(proposal.meta_description)} caractères (> {META_MAX})"),
            ) if cond
        ],
    }


def _ask(ctx: Context, page: dict, info, extra: str = "") -> MetaProposal:
    prompt = (
        f"Page : {page['page']}\n"
        f"Données GSC 28 j : {json.dumps({k: page.get(k) for k in ('clicks', 'impressions', 'ctr', 'position', 'expected_ctr', 'top_queries')}, ensure_ascii=False)}\n"
        f"Title actuel : {info.title if info else 'inconnu'}\n"
        f"Meta actuelle : {info.meta_description if info else 'inconnue'}\n"
        f"H1 : {info.h1 if info else 'inconnu'}\n\n"
        "Le CTR est nettement inférieur à ce qu'on attend à cette position. "
        "Propose un nouveau title et une nouvelle meta description." + extra
    )
    return ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=MetaProposal,
                              effort="medium", max_tokens=8000)


def propose_meta_updates(ctx: Context, analysis: Analysis, limit: int) -> list[int]:
    created: list[int] = []
    for page in analysis.low_ctr_pages:
        if len(created) >= limit:
            break
        key = f"meta:{page['path']}"
        if ctx.db.has_open_dedup(key):
            continue
        info = ctx.site.page(page["page"])
        proposal = _ask(ctx, page, info)
        payload = _meta_payload(page, info, proposal)
        compliance = review(ctx, "balise title et meta description", payload)
        pid = ctx.db.add_proposal(
            agent=AGENT, kind="meta_update", run_id=ctx.run_id, dedup_key=key,
            title="Nouveau title / meta pour " + ("la page d'accueil" if page["path"] == "/" else page["path"]),
            summary=f"CTR {page['ctr'] * 100:.1f} % en position {page['position']} (attendu ~{page['expected_ctr'] * 100:.0f} %)".replace(".", ","),
            payload=payload, compliance=compliance,
        )
        ctx.log(f"Technical SEO : proposition meta #{pid} pour {page['path']}")
        created.append(pid)
    return created


def revise_meta(ctx: Context, old: dict) -> int:
    payload = old["payload"]
    page = {"page": payload["url"], "path": payload["path"], **payload.get("donnees", {}), "top_queries": []}
    info = ctx.site.page(payload["url"])
    extra = (
        f"\n\nTa proposition précédente : title « {payload['title']} », meta « {payload['meta_description']} ».\n"
        f"Retour de Damien à appliquer : {old['feedback']}"
    )
    proposal = _ask(ctx, page, info, extra)
    new_payload = _meta_payload(page, info, proposal)
    compliance = review(ctx, "balise title et meta description", new_payload)
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="meta_update", run_id=ctx.run_id, dedup_key=old.get("dedup_key"),
        title=old["title"] + " (v. corrigée)", summary=old["summary"], payload=new_payload,
        compliance=compliance, parent_id=old["id"],
    )
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def audit_pages(ctx: Context, max_pages: int = 40) -> TechAudit | None:
    urls = ctx.site.sitemap_urls()[:max_pages]
    if not urls:
        return None
    pages = [p for p in (ctx.site.page(u) for u in urls)]
    rows, titles = [], Counter()
    for url, p in zip(urls, pages):
        if p is None:
            rows.append({"url": url, "erreur": "page inaccessible"})
            continue
        titles[p.title] += 1
        rows.append({"url": url, "title": p.title, "title_len": len(p.title), "meta_len": len(p.meta_description),
                     "h1": p.h1, "mots": p.word_count})
    for r in rows:
        if r.get("title") and titles[r["title"]] > 1:
            r["title_duplique"] = True
    prompt = "Relevé des pages du sitemap :\n" + json.dumps(rows, ensure_ascii=False, indent=1)
    return ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=TechAudit,
                              effort="medium", max_tokens=16000)

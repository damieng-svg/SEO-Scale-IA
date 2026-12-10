"""Content Writer : rédige l'article à partir d'un brief validé."""
from __future__ import annotations

import json
import re

from ..db import APPLIED, SUPERSEDED, now_iso
from .base import Context
from .legal_reviewer import review
from .schemas import ArticleDraft

AGENT = "content_writer"


def _write(ctx: Context, brief: dict, previous: dict | None = None, feedback: str = "") -> ArticleDraft:
    answers = brief.get("reponses_damien") or []
    body = {k: v for k, v in brief.items() if k not in ("reponses_damien", "alertes", "en_bref")}
    prompt = "Brief validé par Damien :\n" + json.dumps(body, ensure_ascii=False, indent=1)
    if answers:
        prompt += ("\n\nRéponses de Damien à tes questions : ce sont des faits réels, vécus par lui. Intègre-les "
                   "fidèlement (sans enjoliver ni ajouter de chiffres) : ce sont elles qui rendent l'article unique.\n"
                   + "\n".join(f"- {a['question']}\n  → {a['reponse']}" for a in answers))
    elif brief.get("questions_pour_damien"):
        prompt += ("\n\nDamien n'a pas répondu aux questions du brief : n'invente aucune anecdote ni chiffre à sa "
                   "place ; signale-les dans points_a_verifier.")
    if brief.get("alertes"):
        prompt += "\n\nAlertes du contrôle du brief : " + " ".join(brief["alertes"])
    if brief.get("type") == "mise_a_jour":
        prompt += ("\n\nMise à jour : ne touche pas à ce qui est listé dans a_garder (sections et requêtes qui "
                   "marchent), ajoute a_ajouter, retire a_retirer.")
    if brief.get("url_existante"):
        info = ctx.site.page(brief["url_existante"])
        if info:
            prompt += (
                f"\n\nIl s'agit d'une mise à jour de {info.url} (title actuel : « {info.title} », "
                f"H1 : « {info.h1} », {info.word_count} mots). Conserve le slug existant."
            )
    if previous:
        prompt += (
            "\n\nVersion précédente de l'article (à corriger) :\n"
            + json.dumps(previous, ensure_ascii=False)[:60000]
            + f"\n\nRetour de Damien à appliquer : {feedback}"
        )
    return ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=ArticleDraft,
                              effort="high", max_tokens=64000)


def _save(ctx: Context, brief_proposal: dict, draft: ArticleDraft, parent_id: int | None, suffix: str = "") -> int:
    payload = draft.model_dump() | {
        "brief_id": brief_proposal["id"],
        "type": brief_proposal["payload"].get("type", "nouvel_article"),
        "url_existante": brief_proposal["payload"].get("url_existante", ""),
    }
    compliance = review(ctx, "article de blog", {
        "titre": draft.titre_h1, "meta_title": draft.meta_title, "meta_description": draft.meta_description,
        "chapo": draft.chapo, "corps_html": draft.corps_html, "faq": [f.model_dump() for f in draft.faq],
    })
    words = len(re.sub(r"<[^>]+>", " ", draft.corps_html).split())
    verdict = compliance["verdict"].replace("_", " ")
    return ctx.db.add_proposal(
        agent=AGENT, kind="article_draft", run_id=ctx.run_id, parent_id=parent_id,
        dedup_key=f"article:{brief_proposal['id']}",
        title=f"Article : {draft.titre_h1}{suffix}",
        summary=f"~{words} mots · contrôle déontologique : {verdict}. {draft.chapo}",
        payload=payload, compliance=compliance,
    )


def write_from_approved_briefs(ctx: Context, limit: int) -> list[int]:
    created = []
    for brief in reversed(ctx.db.list_proposals(status="approved", kind="content_brief")):
        if len(created) >= limit:
            break
        draft = _write(ctx, brief["payload"])
        pid = _save(ctx, brief, draft, parent_id=brief["id"])
        ctx.db.set_status(brief["id"], APPLIED, applied_at=now_iso(), apply_result=f"Article rédigé (#{pid})")
        ctx.log(f"Content Writer : article #{pid} depuis le brief #{brief['id']}")
        created.append(pid)
    return created


def revise_article(ctx: Context, old: dict) -> int:
    brief = ctx.db.get_proposal(old["payload"]["brief_id"]) or {"id": old["payload"]["brief_id"], "payload": {}}
    draft = _write(ctx, brief["payload"], previous=old["payload"], feedback=old["feedback"] or "")
    pid = _save(ctx, brief, draft, parent_id=old["id"], suffix=" (v. corrigée)")
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid

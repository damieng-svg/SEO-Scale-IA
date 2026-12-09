"""Content Strategist : idées de contenus (briefs) appuyées sur la Search Console."""
from __future__ import annotations

import json
import re
import unicodedata

from ..analysis import Analysis
from ..db import SUPERSEDED
from .base import Context
from .schemas import ContentIdea, ContentPlan

AGENT = "content_strategist"


def keyword_key(keyword: str) -> str:
    k = unicodedata.normalize("NFKD", keyword.lower()).encode("ascii", "ignore").decode()
    return "brief:" + re.sub(r"[^a-z0-9]+", "-", k).strip("-")


def _context_block(ctx: Context, analysis: Analysis | None) -> str:
    existing = ctx.site.sitemap_urls()
    pipeline = ctx.db.list_proposals(status=["pending", "approved", "needs_revision", "applied"], kind="content_brief",
                                     limit=50)
    data = {
        "urls_existantes": existing,
        "briefs_deja_en_cours_ou_faits": [p["payload"].get("mot_cle_principal") for p in pipeline],
    }
    if analysis:
        data |= {
            "requetes_position_4_20": analysis.striking_distance,
            "cannibalisation": analysis.cannibalisation,
            "requetes_en_recul": analysis.position_drops,
            "top_requetes": analysis.top_queries[:20],
        }
    return json.dumps(data, ensure_ascii=False, indent=1)


def _idea_payload(idea: ContentIdea) -> dict:
    return idea.model_dump()


def propose_plan(ctx: Context, analysis: Analysis | None, limit: int) -> list[int]:
    prompt = (
        f"Propose au maximum {limit} contenus prioritaires pour les prochaines semaines.\n"
        "Ne repropose pas un mot-clé déjà en cours ou déjà traité.\n\n"
        f"Données :\n{_context_block(ctx, analysis)}"
    )
    plan = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=ContentPlan, effort="high",
                              max_tokens=24000)
    created = []
    order = {"haute": 0, "moyenne": 1, "basse": 2}
    for idea in sorted(plan.idees, key=lambda i: order[i.priorite]):
        if len(created) >= limit:
            break
        key = keyword_key(idea.mot_cle_principal)
        if ctx.db.has_open_dedup(key):
            continue
        label = "Mise à jour" if idea.type == "mise_a_jour" else "Nouvel article"
        pid = ctx.db.add_proposal(
            agent=AGENT, kind="content_brief", run_id=ctx.run_id, dedup_key=key,
            title=f"{label} : {idea.titre}",
            summary=f"Mot-clé « {idea.mot_cle_principal} » · priorité {idea.priorite}. {idea.justification}",
            payload=_idea_payload(idea),
        )
        ctx.log(f"Content Strategist : brief #{pid} « {idea.mot_cle_principal} »")
        created.append(pid)
    return created


def revise_brief(ctx: Context, old: dict) -> int:
    prompt = (
        "Voici un brief que Damien t'a demandé de corriger.\n\n"
        f"Brief précédent :\n{json.dumps(old['payload'], ensure_ascii=False, indent=1)}\n\n"
        f"Retour de Damien : {old['feedback']}\n\n"
        "Renvoie un plan contenant exactement une idée : le brief corrigé."
    )
    plan = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=ContentPlan, effort="high",
                              max_tokens=16000)
    idea = plan.idees[0]
    label = "Mise à jour" if idea.type == "mise_a_jour" else "Nouvel article"
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="content_brief", run_id=ctx.run_id, dedup_key=old.get("dedup_key"),
        title=f"{label} : {idea.titre} (v. corrigée)",
        summary=f"Mot-clé « {idea.mot_cle_principal} » · priorité {idea.priorite}. {idea.justification}",
        payload=_idea_payload(idea), parent_id=old["id"],
    )
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def mission_brief(ctx: Context, mission: dict, analysis: Analysis | None = None) -> int | None:
    """Mission confiée par le SEO Director : un brief sur un mot-clé précis, avec son enjeu business."""
    key = keyword_key(mission.get("requete") or mission.get("cible", ""))
    if ctx.db.has_open_dedup(key):
        ctx.log(f"Content Strategist : mission « {mission.get('requete')} » ignorée (déjà en cours).")
        return None
    prompt = (
        "Le SEO Director te confie une mission. Renvoie un plan contenant exactement une idée : le brief.\n\n"
        f"Mission : {json.dumps(mission, ensure_ascii=False, indent=1)}\n\n"
        f"Données :\n{_context_block(ctx, analysis)}"
    )
    plan = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=ContentPlan, effort="high",
                              max_tokens=16000)
    if not plan.idees:
        return None
    idea = plan.idees[0]
    label = "Mise à jour" if idea.type == "mise_a_jour" else "Nouvel article"
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="content_brief", run_id=ctx.run_id, dedup_key=key,
        title=f"{label} : {idea.titre}",
        summary=mission.get("justification_business") or idea.justification,
        payload=_idea_payload(idea) | {"mission": mission},
    )
    ctx.log(f"Content Strategist : mission brief #{pid} « {idea.mot_cle_principal} »")
    return pid

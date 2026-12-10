"""Content Strategist : un brief ne se rédige qu'après enquête (Google, pages classées, nos pages, volumes),
en partant de l'inventaire du contenu, de ce qui amène des rendez-vous et des questions où les IA nous ignorent."""
from __future__ import annotations

import json
import re
import unicodedata

from .. import content_inventory, keywords, leads, tech_crawl
from ..analysis import Analysis
from ..db import SUPERSEDED
from .base import Context
from .schemas import ContentBrief
from .tools import LIRE_PAGE, SEARCH_CONSOLE, lire_page_handler, search_console_handler, strict_schema, tool

AGENT = "content_strategist"
FINISH = "rendre_brief"
MAX_VOLUME_KEYWORDS = 40

VOLUMES = tool(
    "volumes_recherche",
    "Volumes de recherche mensuels Google France (DataForSEO). Payant et plafonné : regroupe en UN appel tous "
    "les mots-clés à vérifier (40 au plus). Les résultats déjà connus sont gratuits (cache 30 jours).",
    {"mots_cles": {"type": "array", "items": {"type": "string"}}},
    ["mots_cles"],
)


def keyword_key(keyword: str) -> str:
    k = unicodedata.normalize("NFKD", keyword.lower()).encode("ascii", "ignore").decode()
    return "brief:" + re.sub(r"[^a-z0-9]+", "-", k).strip("-")


def _volumes_handler(ctx: Context):
    calls = {"n": 0}

    def volumes_recherche(args: dict):
        if calls["n"] >= 2:
            return {"refus": "Deux appels maximum par brief : travaille avec ce que tu as."}
        calls["n"] += 1
        vols = keywords.volumes(ctx, (args.get("mots_cles") or [])[:MAX_VOLUME_KEYWORDS])
        return {"volumes": {k: v.get("volume") for k, v in vols.items()},
                "budget": keywords.budget(ctx.db, ctx.settings, ctx.today)}
    return volumes_recherche


def _context_block(ctx: Context, analysis: Analysis | None) -> str:
    snap = json.loads(ctx.db.get_kv(tech_crawl.SNAPSHOT_KEY) or "null")
    pipeline = ctx.db.list_proposals(status=["pending", "approved", "needs_revision", "applied"], kind="content_brief",
                                     limit=50)
    data = {
        "urls_existantes": [u for u, _ in tech_crawl.ok_pages(snap["pages"])] if snap else ctx.site.sitemap_urls(),
        "pages_qui_vendent": (snap or {}).get("maillage", {}).get("pages_qui_vendent", []),
        "briefs_deja_en_cours_ou_faits": [p["payload"].get("mot_cle_principal") for p in pipeline],
        "rendez_vous": leads.summary(ctx.db, ctx.today),
        **content_inventory.brief_for_agents(ctx.db),
    }
    if analysis:
        data |= {"requetes_position_4_20": analysis.striking_distance, "cannibalisation": analysis.cannibalisation,
                 "requetes_en_recul": analysis.position_drops}
    return json.dumps(data, ensure_ascii=False)


def _investigate(ctx: Context, task: str, analysis: Analysis | None) -> ContentBrief:
    prompt = (
        f"{task}\n\n## Données\n{_context_block(ctx, analysis)}\n\n"
        "## Méthode\n"
        "1. Vérifie dans l'inventaire si une page existante répond déjà à la requête : si oui, c'est une mise à "
        "jour (ou une fusion), pas un nouveau contenu.\n"
        "2. Cherche la requête sur Google (web_search) et lis les 2 ou 3 premiers résultats (lire_page) : format, "
        "longueur, sous-sujets, questions, réponse IA.\n"
        "3. Si besoin, interroge la Search Console et vérifie les volumes (volumes_recherche, un seul appel groupé).\n"
        f"4. Rends le brief complet avec {FINISH}."
    )
    finish = tool(FINISH, "Rends le brief complet.",
                  **{k: v for k, v in strict_schema(ContentBrief).items() if k in ("properties", "required")})
    out = ctx.llm.run_agent(
        system=ctx.system_prompt(AGENT), prompt=prompt, tools=[SEARCH_CONSOLE, LIRE_PAGE, VOLUMES, finish],
        handlers={"search_console": search_console_handler(ctx), "lire_page": lire_page_handler(ctx),
                  "volumes_recherche": _volumes_handler(ctx)},
        finish_tool=FINISH, max_turns=14, effort="high", web_search=True)
    return ContentBrief.model_validate(out)


def _label(brief: ContentBrief) -> str:
    return {"mise_a_jour": "Mise à jour", "page_matiere": "Page matière"}.get(brief.type, "Nouvel article")


def _matter_allowed(ctx: Context, brief: ContentBrief) -> str | None:
    """Règle de Damien : une page par matière seulement si le volume de recherche le justifie."""
    if brief.type != "page_matiere":
        return None
    if brief.volume_mensuel >= content_inventory.MIN_MATTER_VOLUME:
        return None
    vols = keywords.volumes(ctx, [brief.mot_cle_principal])
    v = (vols.get(brief.mot_cle_principal.lower()) or {}).get("volume")
    if v is not None and v >= content_inventory.MIN_MATTER_VOLUME:
        return None
    return (f"Page matière « {brief.mot_cle_principal} » écartée : volume {v if v is not None else 'inconnu'} "
            f"< {content_inventory.MIN_MATTER_VOLUME} recherches/mois.")


def _store(ctx: Context, brief: ContentBrief, *, key: str, summary: str, mission: dict | None = None,
           parent_id: int | None = None, suffix: str = "") -> int | None:
    refused = _matter_allowed(ctx, brief)
    if refused:
        ctx.log("Content Strategist : " + refused)
        return None
    payload = brief.model_dump() | ({"mission": mission} if mission else {})
    return ctx.db.add_proposal(
        agent=AGENT, kind="content_brief", run_id=ctx.run_id, dedup_key=key,
        title=f"{_label(brief)} : {brief.titre}{suffix}", summary=summary, payload=payload, parent_id=parent_id)


def mission_brief(ctx: Context, mission: dict, analysis: Analysis | None = None) -> int | None:
    """Mission confiée par le SEO Director : un brief sur une requête précise, avec son enjeu business."""
    key = keyword_key(mission.get("requete") or mission.get("cible", ""))
    if ctx.db.has_open_dedup(key):
        ctx.log(f"Content Strategist : mission « {mission.get('requete')} » ignorée (déjà en cours).")
        return None
    brief = _investigate(ctx, "Le SEO Director te confie une mission : prépare le brief.\n\n"
                              f"Mission : {json.dumps(mission, ensure_ascii=False)}", analysis)
    pid = _store(ctx, brief, key=key, summary=mission.get("justification_business") or brief.justification,
                 mission=mission)
    if pid:
        ctx.log(f"Content Strategist : brief #{pid} « {brief.mot_cle_principal} »")
    return pid


def revise_brief(ctx: Context, old: dict) -> int | None:
    brief = _investigate(
        ctx, "Damien t'a demandé de corriger ce brief. Garde ce qui était bon, corrige ce qu'il demande.\n\n"
             f"Brief précédent : {json.dumps(old['payload'], ensure_ascii=False)}\n\nRetour de Damien : {old['feedback']}",
        None)
    pid = _store(ctx, brief, key=old.get("dedup_key"), summary=old["summary"], mission=old["payload"].get("mission"),
                 parent_id=old["id"], suffix=" (v. corrigée)")
    if pid:
        ctx.db.set_status(old["id"], SUPERSEDED)
    return pid

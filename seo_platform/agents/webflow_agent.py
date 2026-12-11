"""Agent Webflow : applique dans Webflow une carte validée par Damien (H1, textes, liens, boutons, alt d'un
élément...) via le serveur MCP officiel de Webflow. Il ne publie jamais : Damien publie d'un clic ensuite.

Garde-fous appliqués par le code (pas seulement demandés à l'IA) :
- un seul site : tout appel qui vise un autre site est refusé ;
- outils en liste blanche, et actions destructrices refusées (suppression, déplacement, styles, création,
  publication, branches, envois de fichiers) ;
- au plus 12 modifications par carte ;
- l'agent rend la liste exacte avant / après, affichée sur la carte.
"""
from __future__ import annotations

import json
import threading

from ..db import APPLIED, APPROVED, now_iso
from .base import Context

AGENT = "technical_seo"
FINISH = "rendre_application"
KINDS = ("tech_fix", "internal_links", "conversion_test")
ALLOWED_TOOLS = {"webflow_guide_tool", "data_pages_tool", "data_element_tool", "data_element_settings_tool",
                 "data_assets_tool", "data_sitemap_tool"}
FORBIDDEN = ("remove", "delete", "publish", "merge", "create", "move", "set_style", "set_visibility", "bulk_",
             "upload", "branch", "set_tag", "set_dom_id", "set_display_name", "set_image_asset")
READ_PREFIXES = ("get", "list", "query", "guide")
HIDDEN_PARAMS = {"agent_id", "session_id", "context"}
MAX_WRITES = 12
_lock = threading.Lock()


def _finish_tool() -> dict:
    return {
        "name": FINISH,
        "description": "À appeler une seule fois, à la fin : ce qui a été changé dans Webflow (rien n'est publié).",
        "input_schema": {"type": "object", "additionalProperties": False, "required": ["fait", "changements",
                                                                                       "a_faire_a_la_main"],
                         "properties": {
                             "fait": {"type": "boolean", "description": "true si tout le changement validé est fait"},
                             "changements": {"type": "array", "items": {
                                 "type": "object", "additionalProperties": False,
                                 "required": ["page", "element", "avant", "apres"],
                                 "properties": {"page": {"type": "string"}, "element": {"type": "string"},
                                                "avant": {"type": "string"}, "apres": {"type": "string"}}}},
                             "a_faire_a_la_main": {"type": "string",
                                                   "description": "Ce qui n'a pas pu être fait et pourquoi, sinon vide"}}},
    }


def _actions(args: dict) -> list[str]:
    return [k for a in args.get("actions", []) if isinstance(a, dict) for k in a if k != "label"]


def _site_ids(node) -> set[str]:
    out: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("site_id", "siteId") and isinstance(v, str):
                out.add(v)
            else:
                out |= _site_ids(v)
    elif isinstance(node, list):
        for v in node:
            out |= _site_ids(v)
    return out


def _tools_for_claude(mcp) -> list[dict]:
    tools = []
    for t in mcp.list_tools():
        if t["name"] not in ALLOWED_TOOLS:
            continue
        schema = json.loads(json.dumps(t.get("inputSchema") or {"type": "object", "properties": {}}))
        for h in HIDDEN_PARAMS:
            schema.get("properties", {}).pop(h, None)
        if "required" in schema:
            schema["required"] = [r for r in schema["required"] if r not in HIDDEN_PARAMS]
        tools.append({"name": t["name"], "description": (t.get("description") or "")[:1000], "input_schema": schema})
    return tools


def apply_card(ctx: Context, pid: int) -> str:
    """Fait le changement d'une carte validée. Appelé dans un fil à part (une à la fois)."""
    from ..publisher import _queue_publish, card_brief

    p = ctx.db.get_proposal(pid)
    if not p or p["kind"] not in KINDS or p["status"] != APPROVED or ctx.webflow_mcp is None:
        return "Rien à appliquer."
    site_id = ctx.settings.webflow_site_id
    ctx.db.update_payload(pid, p["payload"] | {"application_en_cours": now_iso()})
    writes: list[dict] = []

    def make_handler(name: str):
        def handler(args: dict):
            if name not in ALLOWED_TOOLS:
                raise ValueError("outil non autorisé")
            bad = [s for s in _site_ids(args) if s != site_id]
            if bad:
                raise ValueError(f"seul le site {site_id} est autorisé")
            acts = _actions(args)
            if any(f in a for a in acts for f in FORBIDDEN):
                raise ValueError("action interdite ici (suppression, déplacement, style, création, publication) : "
                                 "si le changement l'exige, dis-le dans a_faire_a_la_main")
            is_write = any(not a.startswith(READ_PREFIXES) for a in acts)
            if is_write:
                if len(writes) >= MAX_WRITES:
                    raise ValueError("limite de modifications atteinte pour cette carte")
                writes.append({"outil": name, "actions": acts})
            if name in ("data_element_tool", "data_element_settings_tool"):
                args.setdefault("siteId", site_id)
            return ctx.webflow_mcp.call(name, args)[:20000]
        return handler

    try:
        tools = _tools_for_claude(ctx.webflow_mcp)
        handlers = {t["name"]: make_handler(t["name"]) for t in tools}
        prompt = (
            f"Site Webflow {site_id} (seo-avocat.fr). Damien a validé ce changement ; applique-le dans Webflow, "
            "exactement, sans rien publier :\n\n" + "\n".join(card_brief(p)) + "\n\n"
            "Méthode : 1) data_pages_tool > list_pages pour trouver la page ; 2) lis les éléments concernés "
            "(query_elements, get_settings) ; 3) modifie uniquement ce qui est demandé (set_text, set_link, "
            "set_heading_level, set_settings pour un texte alternatif ou un lien) ; 4) relis l'élément modifié. "
            "Ne touche à rien d'autre : pas de style, pas de suppression, pas de nouvelle page, pas de publication. "
            "Si un texte à remplacer n'existe pas mot pour mot, ne devine pas : explique-le dans a_faire_a_la_main. "
            "Pour une page entière (ex. pas de bouton de réservation), propose ce qu'il faudrait faire sans le faire "
            f"si cela demande de créer des éléments. Termine en appelant {FINISH}.")
        out = ctx.llm.run_agent(system=ctx.system_prompt(AGENT), prompt=prompt, tools=tools + [_finish_tool()],
                                handlers=handlers, finish_tool=FINISH, max_turns=16, effort="medium",
                                web_search=False)
    except Exception as exc:
        p = ctx.db.get_proposal(pid)
        payload = {k: v for k, v in p["payload"].items() if k != "application_en_cours"}
        ctx.db.update_payload(pid, payload | {"application_webflow": {"fait": False, "erreur": str(exc)[:300],
                                                                      "modifications": writes, "le": now_iso()[:16]}})
        ctx.db.set_status(pid, APPROVED, apply_result=f"L'agent Webflow n'a pas pu l'appliquer : {str(exc)[:200]}. "
                                                      "Fais-le à la main ou via la séance Webflow.")
        return "erreur"
    p = ctx.db.get_proposal(pid)
    payload = {k: v for k, v in p["payload"].items() if k != "application_en_cours"}
    result = {"fait": bool(out.get("fait")) and bool(writes), "changements": out.get("changements", []),
              "a_faire_a_la_main": out.get("a_faire_a_la_main", ""), "modifications": writes, "le": now_iso()[:16]}
    ctx.db.update_payload(pid, payload | {"application_webflow": result})
    if result["fait"]:
        msg = (f"Appliqué dans Webflow par l'agent ({len(result['changements'])} changement(s), voir avant / après). "
               "En attente de publication : bouton « Publier dans Webflow » sur le tableau de bord.")
        p = ctx.db.get_proposal(pid)
        _queue_publish(ctx.db, p, msg)
        ctx.db.set_status(pid, APPLIED, apply_result=msg)
    else:
        part = " (une partie est faite, voir avant / après)" if writes else ""
        ctx.db.set_status(pid, APPROVED, apply_result=f"L'agent Webflow n'a pas tout fait{part} : "
                                                      f"{result['a_faire_a_la_main'] or 'raison non précisée'}")
    ctx.log(f"Agent Webflow : carte #{pid} {'appliquée' if result['fait'] else 'non appliquée'}")
    return "ok" if result["fait"] else "partiel"


def apply_in_background(context_factory, pid: int) -> bool:
    """Lance l'application dans un fil (l'agent met une à deux minutes). Une carte à la fois."""
    def run():
        with _lock:
            apply_card(context_factory(), pid)
    threading.Thread(target=run, daemon=True).start()
    return True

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
KINDS = ("tech_fix", "internal_links", "conversion_test", "page_insert")
ON_DEMAND = ("owner_action",)  # actions du Director : seulement si Damien clique « faire faire par l'agent »
ALLOWED_TOOLS = {"webflow_guide_tool", "data_pages_tool", "data_element_tool", "data_element_settings_tool",
                 "data_assets_tool", "data_sitemap_tool"}
FORBIDDEN = ("remove", "delete", "publish", "merge", "create", "move", "set_style", "set_visibility", "bulk_",
             "upload", "branch", "set_tag", "set_dom_id", "set_display_name", "set_image_asset", "compress", "update_asset_folder")
READ_PREFIXES = ("get", "list", "query", "guide")
HIDDEN_PARAMS = {"agent_id", "session_id", "context"}
MAX_WRITES = 12
OWNER_METHOD = (
    "\n\nCette carte est une action proposée par le SEO Director, écrite pour un humain. Ne fais que la partie "
    "qui est un changement de texte, de lien, de niveau de titre ou de réglage sur des éléments EXISTANTS du site. "
    "Si l'action se passe hors de Webflow (appel, e-mail, avis client, Google Business Profile, LinkedIn…) ou "
    "demande de créer une page ou des éléments, ne modifie rien : fait = false et explique en une phrase dans "
    "a_faire_a_la_main ce que Damien doit faire lui-même.")
_lock = threading.Lock()

# Problèmes de la page Technique que l'agent sait corriger seul (éléments existants, réglages de page)
AGENT_CODES = {
    "h1_absent": "passe le titre principal existant en H1",
    "h1_multiple": "garde un seul H1, les autres passent en H2",
    "lien_casse": "remplace le lien cassé par la bonne page",
    "lien_redirige": "fait pointer le lien directement vers l'adresse finale",
    "alt_manquant": "écrit le texte alternatif sur l'image",
    "og_absent": "renseigne le titre et l'image de partage",
    "hors_sitemap": "remet la page dans le sitemap",
    "sitemap_non_indexable": "retire du sitemap l'adresse non indexable",
    "noindex": "retire le « noindex » de la page",
    "canonique_autre": "corrige la balise canonique de la page",
    "lang_absent": "déclare la langue de la page",
}
# Pourquoi les autres restent ailleurs (affiché sous chaque problème)
OTHER_ROUTES = {
    "jsonld_absent": "Données structurées : une proposition de balisage arrive chaque semaine, appliquée par l'API.",
    "erreur_http": "Page en erreur : à republier ou à rediriger (redirections réservées au plan Enterprise de l'API).",
    "variante_non_redirigee": "Réglage du domaine dans Webflow (Site settings › Publishing), hors API.",
    "redirection_en_chaine": "Redirections : Site settings › Publishing › 301 redirects (pas d'accès API hors Enterprise).",
    "slash_duplique": "Redirections : Site settings › Publishing › 301 redirects (pas d'accès API hors Enterprise).",
    "soft_404": "Réglage de la page 404 dans Webflow, hors API.",
    "robot_bloque": "robots.txt : Site settings › SEO (pas d'accès API hors Enterprise).",
    "robot_refuse": "Réglage serveur / pare-feu, hors Webflow.",
    "lente": "Hébergement Webflow : rien à corriger page par page.",
    "vitesse_mauvaise": "Vitesse : surtout le poids des images et des scripts, à alléger dans le Designer.",
    "vitesse_moyenne": "Vitesse : surtout le poids des images et des scripts, à alléger dans le Designer.",
    "non_indexee": "Côté Google : demander l'indexation dans Search Console, ou améliorer la page.",
    "canonique_google": "Côté Google : souvent du contenu trop proche d'une autre page, à différencier.",
}


ALT_METHOD = (
    "\n\nTextes alternatifs : pour chaque page, data_element_tool > query_elements avec element_filter "
    "{type: \"Image\"} (puis, pour chaque instance de composant trouvée avec component_filter {}, la même requête "
    "avec scope_component_id = l'id de l'instance). Repère l'image par son assetId (donné ci-dessus, il est aussi "
    "dans l'adresse de l'image). Écris l'alt avec data_element_settings_tool > set_settings, clé \"altText\", "
    "static_text {value: ...} (même texte que proposé ; si aucun n'est proposé, rédige-le : ce que montre l'image, "
    "sans bourrage de mots-clés). Si l'image est dans un composant, ajoute scope_component_id. Si l'image a déjà un "
    "alt dans le Designer, ne la touche pas et note-le (la version en ligne date peut-être d'avant : il suffira de "
    "publier). Si aucune image de la page n'a cet assetId, l'image vient sans doute du CMS ou d'un code "
    "personnalisé : dis-le dans a_faire_a_la_main.")


def fix_with_agent(ctx: Context, code: str) -> tuple[int | None, str]:
    """Bouton « Corriger avec l'agent Webflow » de la page Technique : le clic vaut validation.
    Crée (ou reprend) la carte du problème avec toutes ses pages et la passe en validée.
    L'appelant lance ensuite apply_in_background."""
    from . import technical_seo

    if code not in AGENT_CODES:
        return None, "L'agent Webflow ne corrige pas ce type de problème."
    snap = technical_seo.latest(ctx.db) or {}
    issues = [i for i in snap.get("issues", []) if i["code"] == code]
    if not issues:
        return None, "Ce problème n'apparaît plus au dernier contrôle."
    card = technical_seo._open_card(ctx, f"tech:{code}")
    if card is None:
        ids = technical_seo.fix_cards(ctx, issues, force=True)
        card = ctx.db.get_proposal(ids[0]) if ids else None
    if card is None:
        return None, "Impossible de créer la carte de correction."
    pid = card["id"]
    if card["status"] == APPROVED and _running(card):
        return pid, "L'agent est déjà dessus."
    if card["status"] != APPROVED:
        ctx.db.decide(pid, "approve", "Validé depuis la page Technique (agent Webflow)")
    ctx.db.update_payload(pid, ctx.db.get_proposal(pid)["payload"] | {"application_en_cours": now_iso()})
    return pid, "L'agent Webflow applique la correction."


def _running(card: dict) -> bool:
    """En cours depuis moins de 10 minutes (au-delà : le serveur a redémarré, on peut relancer)."""
    from datetime import datetime, timedelta, timezone

    v = card["payload"].get("application_en_cours")
    if not v:
        return False
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - t < timedelta(minutes=10)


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
    if not p or p["kind"] not in KINDS + ON_DEMAND or p["status"] != APPROVED or ctx.webflow_mcp is None:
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

    if p["kind"] == "tech_fix" and p["payload"].get("code") == "alt_manquant" and not p["payload"].get("alts"):
        from . import technical_seo
        try:  # rédigés ici (en arrière-plan) plutôt que pendant le clic de Damien
            alts = technical_seo.alt_suggestions(ctx, p["payload"].get("pages", []))
            if alts:
                ctx.db.update_payload(pid, ctx.db.get_proposal(pid)["payload"] | {"alts": alts})
        except Exception as exc:
            ctx.log(f"Agent Webflow : alt non rédigés d'avance ({str(exc)[:120]}), l'agent les écrit lui-même")
        p = ctx.db.get_proposal(pid)
    if p["kind"] == "conversion_test":  # texte simple : remplacé par le code ; sinon l'agent IA s'en charge
        from . import link_inserter
        try:
            res = link_inserter.replace_text(ctx, p)
        except Exception:
            res = None
        if res:
            return _finish(ctx, pid, res, res["modifications"])
    if p["kind"] in ("internal_links", "page_insert"):  # sans IA : insertion exacte de ce qui est validé
        from . import link_inserter, page_insert
        try:
            res = (link_inserter if p["kind"] == "internal_links" else page_insert).apply(ctx, p)
        except Exception as exc:
            res = {"fait": False, "changements": [], "a_faire_a_la_main": "", "modifications": [],
                   "erreur": str(exc)[:300]}
        return _finish(ctx, pid, res, res.get("modifications", []))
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
            f"si cela demande de créer des éléments. Termine en appelant {FINISH}."
            + (ALT_METHOD if p["payload"].get("code") == "alt_manquant" else "")
            + (OWNER_METHOD if p["kind"] == "owner_action" else ""))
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
    return _finish(ctx, pid, {"fait": bool(out.get("fait")) and bool(writes), "changements": out.get("changements", []),
                              "a_faire_a_la_main": out.get("a_faire_a_la_main", "")}, writes)


def _finish(ctx: Context, pid: int, out: dict, writes: list[dict]) -> str:
    from ..publisher import _queue_publish

    p = ctx.db.get_proposal(pid)
    payload = {k: v for k, v in p["payload"].items() if k != "application_en_cours"}
    result = {"fait": bool(out.get("fait")) and bool(writes), "changements": out.get("changements", []),
              "a_faire_a_la_main": out.get("a_faire_a_la_main", ""), "modifications": writes, "le": now_iso()[:16]}
    if out.get("erreur"):
        result["erreur"] = out["erreur"]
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
                                                      f"{result['a_faire_a_la_main'] or result.get('erreur') or 'raison non précisée'}")
    ctx.log(f"Agent Webflow : carte #{pid} {'appliquée' if result['fait'] else 'non appliquée'}")
    return "ok" if result["fait"] else "partiel"


def apply_in_background(context_factory, pid: int) -> bool:
    """Lance l'application dans un fil (l'agent met une à deux minutes). Une carte à la fois."""
    def run():
        with _lock:
            apply_card(context_factory(), pid)
    threading.Thread(target=run, daemon=True).start()
    return True


# ---- Ce que ni l'API ni le MCP ne permettent (hors plan Enterprise) : le réglage exact, avec le lien direct ------

SETTINGS_URL = "https://webflow.com/dashboard/sites/seo-avocat/{tab}"


def manual_steps(snap: dict | None, code: str, pages: list[dict]) -> dict | None:
    """Pour un réglage à faire soi-même : l'onglet Webflow à ouvrir et les valeurs exactes à coller."""
    import re
    from urllib.parse import urlparse

    from . import technical_seo

    def path(u: str) -> str:
        return urlparse(u).path or "/"
    rows: list[tuple[str, str]] = []
    if code == "erreur_http":
        for pg in pages:
            to = technical_seo.related_pages(snap, pg["url"], n=1) if snap else []
            rows.append((path(pg["url"]), path(to[0]) if to else "/"))
        return {"lien": SETTINGS_URL.format(tab="publishing"), "onglet": "Publishing › 301 redirects",
                "explication": "Ajoute chaque ligne (ancienne adresse → nouvelle), puis publie. Nouvelle adresse = la "
                               "page la plus proche du sujet : change-la si tu préfères.", "lignes": rows}
    if code == "slash_duplique":
        rows = [(path(pg["url"]), path(pg["url"]).rstrip("/") or "/") for pg in pages]
        return {"lien": SETTINGS_URL.format(tab="publishing"), "onglet": "Publishing › 301 redirects",
                "explication": "Redirige la version avec « / » final vers celle sans.", "lignes": rows}
    if code == "redirection_en_chaine":
        for pg in pages:
            m = re.search(r"avant (\S+)", pg.get("detail", ""))
            rows.append((path(pg["url"]), path(m.group(1)) if m else "?"))
        return {"lien": SETTINGS_URL.format(tab="publishing"), "onglet": "Publishing › 301 redirects",
                "explication": "Modifie la redirection existante pour qu'elle aille directement à l'adresse finale.",
                "lignes": rows}
    if code == "variante_non_redirigee":
        return {"lien": SETTINGS_URL.format(tab="publishing"), "onglet": "Publishing › Production",
                "explication": "Choisis www.seo-avocat.fr comme domaine par défaut (« Make default ») : les autres "
                               "versions redirigeront dessus. Puis publie.", "lignes": []}
    if code == "robot_bloque":
        bots = [re.split(r"\s", pg.get("detail", ""))[0] for pg in pages]
        return {"lien": SETTINGS_URL.format(tab="seo"), "onglet": "SEO › robots.txt",
                "explication": "Supprime les lignes « Disallow » qui visent ces robots (ou leur bloc « User-agent ») : "
                               + ", ".join(bots) + ". Puis publie.", "lignes": []}
    if code == "soft_404":
        return {"lien": SETTINGS_URL.format(tab="general"), "onglet": "Pages › 404",
                "explication": "Vérifie que la page 404 existe et est publiée : une adresse inconnue doit répondre 404.",
                "lignes": []}
    return None

"""Pose dans Webflow les liens internes validés par Damien, sans IA et sans qu'il touche au site.

Pour chaque phrase validée : on retrouve le paragraphe exact qui la contient (texte simple, sans lien ni mise en
forme à l'intérieur), on insère juste après un paragraphe identique où la phrase est remplacée par la version
validée avec le lien (mêmes classes que l'original), on vérifie qu'il est bien là, puis on retire l'ancien
paragraphe. Tout le reste de la page est intact ; rien n'est publié.

Garde-fous du code : seulement les pages et paragraphes de la carte ; si la phrase n'est pas trouvée mot pour
mot, ou si le paragraphe contient déjà un lien ou du gras, on ne touche à rien et on le dit.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import urlparse

QUOTES = str.maketrans({"’": "'", "‘": "'", " ": " ", " ": " ", "“": '"', "”": '"', "«": '"', "»": '"'})


def _norm(t: str) -> str:
    """Même longueur que le texte d'origine (un caractère pour un caractère) : les positions restent valables."""
    return (t or "").translate(QUOTES).lower()


def _json_objects(text: str):
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(text[i:])
            yield obj
            i = text.find("{", i + end)
        except ValueError:
            i = text.find("{", i + 1)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _call(mcp, tool: str, site_id: str, page_id: str | None, actions: list[dict]) -> list[dict]:
    args = {"actions": actions} | ({"siteId": site_id, "pageId": page_id} if page_id else {})
    text = mcp.call(tool, args)
    return [n for o in _json_objects(text) for n in _walk(o)]


def _page_id(mcp, site_id: str, path: str) -> str | None:
    nodes = _call(mcp, "data_pages_tool", site_id, None,
                  [{"label": "pages", "list_pages": {"site_id": site_id, "limit": 100}}])
    want = path.rstrip("/") or "/"
    for n in nodes:
        if "publishedPath" in n and ((n.get("publishedPath") or "").rstrip("/") or "/") == want:
            return n.get("id")
    return None


def _paragraphs(mcp, site_id: str, page_id: str, text_filter: str = "") -> list[dict]:
    q = {"label": "p", "element_filter": {"type": "Paragraph"} | ({"text": text_filter} if text_filter else {}),
         "limit": 200, "children_depth": 2}
    nodes = _call(mcp, "data_element_tool", site_id, page_id, [{"label": "lire", "query_elements": {"queries": [q]}}])
    return [n for n in nodes if n.get("type") == "Paragraph" and isinstance(n.get("id"), dict)]


def _text(p: dict) -> str:
    return "".join(c.get("textContent", "") for c in p.get("children", []) if c.get("type") == "String")


def _is_plain(p: dict) -> bool:
    return bool(p.get("children")) and all(c.get("type") == "String" for c in p["children"])


def build_html(full: str, old: str, new: str, anchor: str, href: str, classes: list[str],
               link_class: str = "link-underline") -> str | None:
    """Le paragraphe entier, la phrase remplacée, le lien sur l'ancre. None si un morceau est introuvable."""
    i = _norm(full).find(_norm(old).strip())
    if i < 0:
        return None
    j = _norm(new).find(_norm(anchor))
    if j < 0 or not anchor.strip():
        return None
    before, after = full[:i], full[i + len(old.strip()):]
    sent_before, sent_after = new[:j], new[j + len(anchor):]
    cls = f' class="{html.escape(" ".join(classes))}"' if classes else ""
    lcls = f' class="{html.escape(link_class)}"' if link_class else ""
    return (f"<p{cls}>{html.escape(before + sent_before)}<a href=\"{html.escape(href)}\"{lcls}>"
            f"{html.escape(new[j:j + len(anchor)])}</a>{html.escape(sent_after + after)}</p>")


def apply(ctx, p: dict) -> dict:
    """Pose les liens de la carte. Renvoie le résultat au format de l'agent Webflow (avant / après)."""
    mcp, site_id = ctx.webflow_mcp, ctx.settings.webflow_site_id
    d = p["payload"]
    href = urlparse(d["cible"]).path or "/"
    exclus = set(d.get("exclus", []))
    changes, manual, writes = [], [], []
    pages: dict[str, str | None] = {}
    for k, sg in enumerate(d.get("suggestions", [])):
        if k in exclus:
            continue
        path = urlparse(sg["page_source"]).path or "/"
        if path not in pages:
            pages[path] = _page_id(mcp, site_id, path)
        pid = pages[path]
        if not pid:
            manual.append(f"{path} : page introuvable dans Webflow")
            continue
        old = sg["phrase_existante"].strip()
        paras = [x for x in _paragraphs(mcp, site_id, pid) if _norm(old) in _norm(_text(x))]
        if not paras:
            manual.append(f"{path} : phrase introuvable mot pour mot (« {old[:60]}… »)")
            continue
        para = paras[0]
        if not _is_plain(para):
            manual.append(f"{path} : le paragraphe contient déjà un lien ou une mise en forme, je n'y touche pas")
            continue
        full = _text(para)
        code = build_html(full, old, sg["nouvelle_phrase"], sg["ancre"], href, para.get("styleNames") or [])
        if not code:
            manual.append(f"{path} : l'ancre « {sg['ancre']} » n'est pas dans la nouvelle phrase")
            continue
        _call(mcp, "data_whtml_builder", site_id, pid, [{
            "build_label": "lien", "parent_element_id": para["id"], "creation_position": "after", "html": code}])
        writes.append({"outil": "data_whtml_builder", "actions": ["insert_after"]})
        anchor_chunk = sg["ancre"][:40]
        fresh = [x for x in _paragraphs(mcp, site_id, pid, anchor_chunk)
                 if x["id"] != para["id"] and any(c.get("type") == "Link" for c in x.get("children", []))]
        if not fresh:
            manual.append(f"{path} : nouveau paragraphe non retrouvé après insertion, l'ancien est gardé (à vérifier)")
            continue
        new_id = fresh[0]["id"]
        if (fresh[0].get("styleNames") or []) != (para.get("styleNames") or []) and para.get("styleNames"):
            _call(mcp, "data_element_tool", site_id, pid, [{"label": "classes", "set_style": {
                "id": new_id, "style_names": para["styleNames"]}}])
        _call(mcp, "data_element_tool", site_id, pid, [{"label": "ancien", "remove_element": {"id": para["id"]}}])
        writes.append({"outil": "data_element_tool", "actions": ["remove_element (paragraphe remplacé)"]})
        changes.append({"page": path, "element": f"paragraphe (lien sur « {sg['ancre']} » vers {href})",
                        "avant": old, "apres": sg["nouvelle_phrase"]})
    return {"fait": bool(changes) and not manual, "changements": changes,
            "a_faire_a_la_main": " ; ".join(manual), "modifications": writes}


def apply_review(db, pid: int, keep: set[int], form: dict) -> None:
    """Revue ligne par ligne de Damien : phrase et ancre modifiables, lignes décochées écartées avec leur raison."""
    p = db.get_proposal(pid)
    sugs = p["payload"].get("suggestions", [])
    for i, sg in enumerate(sugs):
        for field in ("nouvelle_phrase", "ancre"):
            v = (form.get(f"{field}_{i}") or "").strip()
            if v and v != sg[field]:
                sg.setdefault("modifie_par_damien", {})[field] = {"ia": sg[field], "damien": v}
                sg[field] = v
        if i in keep and _norm(sg["ancre"]) not in _norm(sg["nouvelle_phrase"]):
            keep.discard(i)
            sg["refus"] = "l'ancre n'est pas dans la phrase : ligne écartée, corrige-la et revalide"
        reason = (form.get(f"raison_{i}") or "").strip()
        if i not in keep and reason:
            sg["refus"] = reason
    db.update_payload(pid, p["payload"] | {"suggestions": sugs,
                                           "exclus": [i for i in range(len(sugs)) if i not in keep]})


TEXT_TYPES = ("Heading", "Paragraph", "Link", "Button", "TextBlock", "Block", "ListItem")


def replace_text(ctx, p: dict) -> dict | None:
    """Test de conversion validé : remplace texte_actuel par texte_nouveau dans l'élément qui le porte, s'il est
    en texte simple. None si l'élément n'est pas trouvé proprement (l'agent IA prend alors le relais)."""
    mcp, site_id = ctx.webflow_mcp, ctx.settings.webflow_site_id
    d = p["payload"]
    old, new = (d.get("texte_actuel") or "").strip(), (d.get("texte_nouveau") or "").strip()
    if not old or not new:
        return None
    path = urlparse(d.get("url", "")).path or "/"
    pid = _page_id(mcp, site_id, path)
    if not pid:
        return None
    nodes = _call(mcp, "data_element_tool", site_id, pid, [{"label": "texte", "query_elements": {"queries": [
        {"label": "t", "element_filter": {"text": old[:60]}, "limit": 20, "children_depth": 2}]}}])

    def own_text(n: dict) -> str:
        return n.get("textContent") or _text(n)
    cands = [n for n in nodes if n.get("type") in TEXT_TYPES and isinstance(n.get("id"), dict)
             and _norm(old) in _norm(own_text(n))
             and all(c.get("type") == "String" for c in n.get("children", []))]
    if not cands:
        return None
    el = min(cands, key=lambda n: len(own_text(n)))
    full = own_text(el)
    i = _norm(full).find(_norm(old))
    updated = full[:i] + new + full[i + len(old):]
    _call(mcp, "data_element_tool", site_id, pid, [{"label": "texte", "set_text": {"id": el["id"], "text": updated}}])
    return {"fait": True, "changements": [{"page": path, "element": el.get("type", "texte"), "avant": full,
                                           "apres": updated}],
            "a_faire_a_la_main": "", "modifications": [{"outil": "data_element_tool", "actions": ["set_text"]}]}


TAG_KEY = "marquage_liens_calcom"


def tag_booking_links(ctx, todo: list[dict]) -> dict:
    """Remplace chaque lien cal.com non marqué par sa version avec la page d'origine (set_link), page par page.
    Les liens d'un composant partagé (menu, pied de page) ne sont pas dans la page : signalés, pas touchés."""
    from ..publisher import PUBLISH_KEY, pending_publish

    mcp, site_id, db = ctx.webflow_mcp, ctx.settings.webflow_site_id, ctx.db
    report = {"le": __import__("seo_platform.db", fromlist=["now_iso"]).now_iso()[:16], "pages": []}
    for pg in todo:
        path = urlparse(pg["url"]).path or "/"
        line = {"page": path, "marques": 0, "restants": []}
        report["pages"].append(line)
        try:
            pid = _page_id(mcp, site_id, path)
            if not pid:
                line["restants"] = ["page introuvable dans Webflow"]
                continue
            links = _call(mcp, "data_element_tool", site_id, pid, [{"label": "liens", "query_elements": {"queries": [
                {"label": "l", "element_filter": {"type": "Link"}, "limit": 200}]}}])
            for want in pg.get("a_marquer", []):
                hits = [n for n in links if isinstance(n.get("id"), dict) and want["actuel"] in (
                    ((n.get("settings") or {}).get("link") or {}).get("href", ""),
                    (n.get("attributes") or {}).get("href", ""))]
                for n in hits:
                    _call(mcp, "data_element_tool", site_id, pid, [{"label": "utm", "set_link": {
                        "id": n["id"], "linkType": "url", "link": want["nouveau"]}}])
                    line["marques"] += 1
                if not hits:
                    line["restants"].append(want["actuel"])
        except Exception as exc:
            line["restants"].append(f"erreur : {str(exc)[:150]}")
    db.set_kv(TAG_KEY, json.dumps(report, ensure_ascii=False))
    done = [x for x in report["pages"] if x["marques"]]
    if done:
        items = [i for i in pending_publish(db) if i["id"] != "utm"]
        items.append({"id": "utm", "titre": f"Liens de réservation marqués sur {len(done)} page(s)",
                      "pages": [p["url"] for p in todo if (urlparse(p["url"]).path or "/") in {x["page"] for x in done}],
                      "le": report["le"], "lien": "/conversion"})
        db.set_kv(PUBLISH_KEY, json.dumps(items, ensure_ascii=False))
    return report

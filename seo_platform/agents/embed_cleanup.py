"""Retire des blocs « HTML Embed » d'une page les JSON-LD illisibles (JSON invalide), une fois qu'un JSON-LD
valide validé par Damien a été écrit dans les réglages SEO de la page. Sans IA ; seul le bloc <script> fautif
est retiré, le reste du code de l'embed est gardé tel quel. Rien n'est publié."""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from .link_inserter import _call, _page_id

LD = re.compile(r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>\s*", re.I | re.S)


def strip_invalid(code: str) -> tuple[str, int]:
    removed = 0

    def repl(m):
        nonlocal removed
        try:
            json.loads(m.group(1))
            return m.group(0)
        except ValueError:
            removed += 1
            return ""
    return LD.sub(repl, code or ""), removed


def clean(ctx, url: str) -> str:
    mcp, site_id = ctx.webflow_mcp, ctx.settings.webflow_site_id
    path = urlparse(url).path or "/"
    pid = _page_id(mcp, site_id, path)
    if not pid:
        return f"Page {path} introuvable dans Webflow."
    nodes = _call(mcp, "data_element_tool", site_id, pid, [{"label": "embeds", "query_elements": {"queries": [
        {"label": "e", "element_filter": {"type": "HtmlEmbed"}, "limit": 50}]}}])
    embeds = [n["id"] for n in nodes if n.get("type") == "HtmlEmbed" and isinstance(n.get("id"), dict)]
    fixed = 0
    for eid in embeds:
        got = _call(mcp, "data_element_settings_tool", site_id, pid, [{"label": "code", "get_settings": {
            "type": "all_resolved_settings", "element_id": eid}}])
        code = next((n.get("value") for n in got if n.get("key") == "code" and isinstance(n.get("value"), str)), None)
        if code is None:
            continue
        new, removed = strip_invalid(code)
        if removed:
            _call(mcp, "data_element_settings_tool", site_id, pid, [{"label": "nettoyage", "set_settings": {
                "operations": [{"element_id": eid, "settings": [{"key": "code", "static_text": {"value": new}}]}]}}])
            fixed += removed
    if fixed:
        return f"{fixed} bloc(s) JSON-LD illisible(s) retiré(s) des « HTML Embed » de {path}."
    return (f"Aucun JSON-LD illisible dans les « HTML Embed » de {path} : s'il est dans le custom code de la page "
            "(Pages › roue › Custom code), retire-le là (1 minute) ; le nouveau est déjà en place.")

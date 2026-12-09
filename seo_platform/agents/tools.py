"""Outils partagés par les agents qui enquêtent (SEO Director, SEO Analyst)."""
from __future__ import annotations

from ..sources.gsc import period
from .base import Context


def tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name, "description": description, "strict": True,
        "input_schema": {"type": "object", "properties": properties, "required": required,
                         "additionalProperties": False},
    }


SEARCH_CONSOLE = tool(
    "search_console",
    "Interroge la Search Console de seo-avocat.fr. Utilise des filtres pour creuser une requête ou une page.",
    {
        "dimensions": {"type": "array", "items": {"type": "string", "enum": ["query", "page", "date", "device"]}},
        "jours": {"type": "integer", "description": "Période en jours (7 à 90)"},
        "filtre_requete": {"type": "string", "description": "Texte contenu dans la requête, vide sinon"},
        "filtre_page": {"type": "string", "description": "Texte contenu dans l'URL, vide sinon"},
        "limite": {"type": "integer", "description": "Nombre de lignes (max 200)"},
    },
    ["dimensions", "jours", "filtre_requete", "filtre_page", "limite"],
)

LIRE_PAGE = tool(
    "lire_page",
    "Lit une page web (la nôtre ou celle d'un concurrent) : title, meta, H1, intertitres, début du texte.",
    {"url": {"type": "string"}},
    ["url"],
)


def search_console_handler(ctx: Context):
    def search_console(args: dict):
        if ctx.gsc is None:
            return {"erreur": "Search Console non connectée"}
        days = max(7, min(int(args.get("jours") or 28), 90))
        start, end = period(days, today=ctx.today)
        filters = {"query": args.get("filtre_requete", ""), "page": args.get("filtre_page", "")}
        rows = ctx.gsc.query(start, end, args.get("dimensions") or ["query"],
                             row_limit=max(1, min(int(args.get("limite") or 50), 200)),
                             filters={k: v for k, v in filters.items() if v})
        return {"periode": [start.isoformat(), end.isoformat()],
                "lignes": [{"cles": r.keys, "clics": r.clicks, "impressions": r.impressions,
                            "ctr": round(r.ctr, 4), "position": round(r.position, 1)} for r in rows]}
    return search_console


def lire_page_handler(ctx: Context):
    def lire_page(args: dict):
        info = ctx.site.page(args["url"])
        if info is None:
            return {"erreur": "page inaccessible"}
        return {"url": info.url, "title": info.title, "meta": info.meta_description, "h1": info.h1,
                "mots": info.word_count, "intertitres": info.headings, "texte": info.text[:4000]}
    return lire_page


def strict_schema(model) -> dict:
    """Schéma JSON d'un modèle pydantic, aplati pour un outil `strict` (pas de $ref, tout requis)."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            out = {k: walk(v) for k, v in node.items() if k not in ("title", "default")}
            if out.get("type") == "object" and "properties" in out:
                out["required"] = list(out["properties"])
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(raw)

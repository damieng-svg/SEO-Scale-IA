"""Legal Reviewer : contrôle déontologique de chaque contenu avant validation."""
from __future__ import annotations

import json

from .base import Context
from .schemas import ComplianceReport, LegalFixes

AGENT = "legal_reviewer"


def review(ctx: Context, content_type: str, content: dict) -> dict:
    prompt = (
        f"Type de contenu : {content_type}\n"
        "Cadre : contenu publié sur le site de l'agence seo-avocat.fr (cadre A), qui donne des conseils "
        "aux avocats (cadre B pour tout conseil donné).\n\n"
        "Contenu à contrôler (JSON) :\n"
        f"{json.dumps(content, ensure_ascii=False, indent=2)}"
    )
    report = ctx.llm.structured(
        system=ctx.system_prompt(AGENT), prompt=prompt, schema=ComplianceReport, effort="high",
        max_tokens=16000,
    )
    return report.model_dump()


# ---- Bouton « Appliquer les corrections du Legal Reviewer » ------------------------------------

FIXABLE = ("bloquant", "a_corriger")
SKIP_KEYS = {"url", "path", "cible", "page_source", "src", "page", "code", "codes", "mission", "images", "svg",
             "jsonld", "donnees", "corrections_deontologie"}
CONTENT_TYPES = {"meta_update": "balise title et meta description", "content_brief": "brief de contenu",
                 "schema_markup": "données structurées JSON-LD", "internal_links": "phrases de liens internes",
                 "authority_outreach": "message de prise de contact", "conversion_test": "texte de test de conversion",
                 "tech_bundle": "balises title, meta description et textes alternatifs",
                 "owner_action": "action à réaliser par Damien"}


def _texts(node, out: list[str], key: str = "") -> None:
    if key in SKIP_KEYS:
        return
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for k, v in node.items():
            _texts(v, out, k)
    elif isinstance(node, list):
        for v in node:
            _texts(v, out, key)


def _replace(node, avant: str, apres: str, key: str = ""):
    if key in SKIP_KEYS:
        return node, 0
    if isinstance(node, str):
        return (node.replace(avant, apres), 1) if avant in node else (node, 0)
    if isinstance(node, dict):
        n, out = 0, {}
        for k, v in node.items():
            out[k], c = _replace(v, avant, apres, k)
            n += c
        return out, n
    if isinstance(node, list):
        n, out = 0, []
        for v in node:
            nv, c = _replace(v, avant, apres, key)
            out.append(nv)
            n += c
        return out, n
    return node, 0


def can_fix(p: dict) -> bool:
    return (p["status"] == "pending" and p["kind"] in CONTENT_TYPES and bool(p.get("compliance"))
            and any(i["gravite"] in FIXABLE for i in p["compliance"].get("problemes", [])))


def apply_fixes(ctx: Context, p: dict) -> str:
    """Remplacements exacts proposés par l'IA à partir des remarques, appliqués par le code, puis nouvelle relecture."""
    issues = [i for i in p["compliance"].get("problemes", []) if i["gravite"] in FIXABLE]
    if not issues:
        return "Rien à corriger."
    texts: list[str] = []
    _texts(p["payload"], texts)
    prompt = (
        "Le Legal Reviewer a relevé ces problèmes. Pour chacun, copie le passage exact du contenu (avant) et donne "
        "sa version corrigée (après), en suivant sa correction proposée. Ne touche à rien d'autre ; garde le sens "
        "commercial et les longueurs (title 60 caractères maximum, meta 155).\n\n"
        + "\n".join(f"- ({i['gravite']}) « {i['extrait']} » : {i['explication']} → {i['correction_proposee']}"
                     for i in issues)
        + "\n\nTextes du contenu :\n" + json.dumps(list(dict.fromkeys(texts)), ensure_ascii=False)[:40000])
    fixes = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=LegalFixes, effort="medium",
                               max_tokens=6000)
    payload, applied, missed = p["payload"], [], []
    for f in fixes.corrections:
        if not f.avant or f.avant == f.apres:
            continue
        payload, n = _replace(payload, f.avant, f.apres)
        (applied if n else missed).append({"avant": f.avant, "apres": f.apres})
    if not applied:
        return "Aucune correction n'a pu être appliquée telle quelle : demande une correction avec un commentaire."
    if p["kind"] == "meta_update" and payload.get("variantes"):
        from .technical_seo import select_variant
        payload = select_variant(payload, payload.get("choix", 0))
    payload["corrections_deontologie"] = (p["payload"].get("corrections_deontologie") or []) + applied
    ctx.db.update_payload(p["id"], payload)
    content: dict = {}
    for k, v in payload.items():
        if k not in SKIP_KEYS and k != "corrections_deontologie" and isinstance(v, (str, list, dict)):
            content[k] = v
    new = review(ctx, CONTENT_TYPES[p["kind"]], content)
    ctx.db.update_compliance(p["id"], new)
    msg = f"{len(applied)} correction(s) appliquée(s), nouvelle relecture : {new['verdict'].replace('_', ' ')}."
    if missed:
        msg += f" {len(missed)} non appliquée(s) (passage introuvable)."
    return msg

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
        + _jurisprudence(ctx.db)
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
CONTENT_TYPES = {"page_insert": "bloc ajouté à une page du site (section ou bouton de réservation)", "meta_update": "balise title et meta description", "content_brief": "brief de contenu",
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


DISAGREE_KEY = "legal_disagreements"


def disagreements(db) -> list[dict]:
    return json.loads(db.get_kv(DISAGREE_KEY) or "[]")


def _jurisprudence(db) -> str:
    items = disagreements(db)[-15:]
    if not items:
        return ""
    return ("\n\nRemarques que Damien a contestées sur des contenus précédents (sa jurisprudence : ne les "
            "refais pas pour un cas semblable, sauf règle déontologique claire qu'il aurait mal comprise, et "
            "dans ce cas explique-le) :\n"
            + "\n".join(f"- {d['date']} « {d['extrait']} » ({d['regle']}) : {d['raison']}" for d in items))


def can_fix(p: dict) -> bool:
    return p["status"] == "pending" and p["kind"] in CONTENT_TYPES and bool((p.get("compliance") or {}).get("problemes"))


def _payload_texts(payload: dict) -> str:
    texts: list[str] = []
    _texts(payload, texts)
    return "\n".join(texts)


def apply_choices(ctx: Context, p: dict, choices: dict[int, dict], today: str) -> str:
    """Revue ligne par ligne par Damien : appliquer (texte proposé ou modifié), ou contester avec une raison.

    choices[i] = {"appliquer": bool, "texte": str, "raison": str} pour chaque remarque du Legal Reviewer."""
    comp = p["compliance"]
    issues = comp.get("problemes", [])
    payload, applied, missed, contested, need_llm = p["payload"], [], [], [], []
    for i, issue in enumerate(issues):
        ch = choices.get(i, {})
        if ch.get("appliquer"):
            text = (ch.get("texte") or "").strip()
            if text and issue["extrait"] and issue["extrait"] in _payload_texts(payload):
                payload, n = _replace(payload, issue["extrait"], text)
                applied.append({"avant": issue["extrait"], "apres": text, "par": "damien" if text !=
                                issue.get("remplacement") else "legal_reviewer"})
            else:
                need_llm.append((issue, text))
        elif (ch.get("raison") or "").strip():
            contested.append(issue | {"raison_damien": ch["raison"].strip()})
    if need_llm:  # passage pas retrouvé mot pour mot, ou pas de texte : l'IA localise et corrige
        texts: list[str] = []
        _texts(payload, texts)
        prompt = (
            "Pour chaque remarque, copie le passage exact du contenu (avant) et donne sa version corrigée (après). "
            "Si Damien a écrit le texte voulu, utilise-le tel quel. Ne touche à rien d'autre ; garde les longueurs "
            "(title 60 caractères maximum, meta 155).\n\n"
            + "\n".join(f"- « {iss['extrait']} » : {iss['explication']} → {iss['correction_proposee']}"
                         + (f" | texte voulu par Damien : « {t} »" if t else "") for iss, t in need_llm)
            + "\n\nTextes du contenu :\n" + json.dumps(list(dict.fromkeys(texts)), ensure_ascii=False)[:40000])
        fixes = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=LegalFixes,
                                   effort="medium", max_tokens=6000)
        for f in fixes.corrections:
            if not f.avant or f.avant == f.apres:
                continue
            payload, n = _replace(payload, f.avant, f.apres)
            (applied if n else missed).append({"avant": f.avant, "apres": f.apres, "par": "ia"})
    if contested:
        dis = disagreements(ctx.db) + [{"date": today, "type": p["kind"], "extrait": c["extrait"], "regle": c["regle"],
                                        "raison": c["raison_damien"]} for c in contested]
        ctx.db.set_kv(DISAGREE_KEY, json.dumps(dis[-40:], ensure_ascii=False))
    if applied:
        if p["kind"] == "meta_update" and payload.get("variantes"):
            from .technical_seo import select_variant
            payload = select_variant(payload, payload.get("choix", 0))
        payload["corrections_deontologie"] = (p["payload"].get("corrections_deontologie") or []) + applied
        ctx.db.update_payload(p["id"], payload)
        content = {k: v for k, v in payload.items() if k not in SKIP_KEYS and k != "corrections_deontologie"
                   and isinstance(v, (str, list, dict))}
        new = review(ctx, CONTENT_TYPES.get(p["kind"], p["kind"]), content)  # relit avec la jurisprudence à jour
    else:
        rest = [iss for iss in issues if iss["extrait"] not in {c["extrait"] for c in contested}]
        new = comp | {"problemes": rest}
        if not any(i["gravite"] in FIXABLE for i in rest):
            new["verdict"] = "conforme"
    new["contestees"] = (comp.get("contestees") or []) + [
        {"extrait": c["extrait"], "regle": c["regle"], "gravite": c["gravite"], "raison": c["raison_damien"]}
        for c in contested]
    ctx.db.update_compliance(p["id"], new)
    parts = []
    if applied:
        parts.append(f"{len(applied)} correction(s) appliquée(s), nouvelle relecture : {new['verdict'].replace('_', ' ')}")
    if contested:
        parts.append(f"{len(contested)} remarque(s) contestée(s), gardée(s) en mémoire pour le Legal Reviewer")
    if missed:
        parts.append(f"{len(missed)} passage(s) introuvable(s) : demande une correction avec un commentaire")
    return ". ".join(parts) + "." if parts else "Rien de coché : aucune modification."


def apply_fixes(ctx: Context, p: dict) -> str:
    """Tout appliquer tel que proposé (raccourci)."""
    choices = {i: {"appliquer": iss["gravite"] in FIXABLE, "texte": iss.get("remplacement", "")}
               for i, iss in enumerate(p["compliance"].get("problemes", []))}
    from datetime import date
    return apply_choices(ctx, p, choices, date.today().isoformat())

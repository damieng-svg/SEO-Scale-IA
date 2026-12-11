"""Retouches de Damien avant validation, pour les cartes du SEO Director et des autres agents.

Chaque champ modifié est enregistré (IA → Damien) dans la carte et dans un journal court que les agents
relisent (voir Context.system_prompt) : ils apprennent de ce que Damien corrige, pas seulement de ce qu'il refuse.
"""
from __future__ import annotations

import json
import re

from .db import Database

LOG_KEY = "retouches_damien"
PAID = re.compile(r"r[ée]mun[ée]r|contrepartie|\bpa(?:yer|iement)\b|sponsoris|[ée]change de liens|lien payant|"
                  r"article payant|backlink", re.I)


def _clean(v) -> str:
    return re.sub(r"\r\n?", "\n", str(v or "")).strip()


def _lines(v: str) -> list[str]:
    return [re.sub(r"^\s*[-•*]\s*", "", x).strip() for x in _clean(v).split("\n") if x.strip()]


def _log(db: Database, p: dict, changed: dict) -> None:
    log = json.loads(db.get_kv(LOG_KEY) or "[]")
    for field, v in changed.items():
        log.append({"agent": p["agent"], "kind": p["kind"], "titre": p["title"], "champ": field,
                    "ia": str(v["ia"])[:300], "damien": str(v["damien"])[:300]})
    db.set_kv(LOG_KEY, json.dumps(log[-60:], ensure_ascii=False))


def recent_for(db: Database, agent: str, n: int = 8) -> list[dict]:
    return [x for x in json.loads(db.get_kv(LOG_KEY) or "[]") if x["agent"] == agent][-n:]


# Champs simples : (clé du payload, nom du champ dans le formulaire, liste ?)
FIELDS = {
    "strategy_update": [("plan", "plan_edit", False)],
    "owner_action": [("etapes", "etapes_edit", False)],
    "content_brief": [("mot_cle_principal", "mot_cle_edit", False), ("angle", "angle_edit", False),
                      ("title", "title_edit", False), ("h1", "h1_edit", False),
                      ("meta_description", "meta_edit", False), ("plan", "plan_edit", True)],
    "article_draft": [("meta_title", "meta_title_edit", False), ("meta_description", "meta_edit", False),
                      ("titre_h1", "h1_edit", False), ("chapo", "chapo_edit", False)],
    "authority_outreach": [("objet", "objet_edit", False), ("message", "message_edit", False)],
}


def apply(db: Database, p: dict, form: dict) -> str:
    """Enregistre les retouches d'une carte encore à valider. Renvoie un message d'erreur, ou "" si tout va bien."""
    kind, d = p["kind"], dict(p["payload"])
    if kind == "google_rules":
        return _rules(db, p, form)
    changed = {}
    for key, name, is_list in FIELDS.get(kind, []):
        if name not in form:
            continue
        v = _lines(form[name]) if is_list else _clean(form[name])
        old = d.get(key)
        if not v or v == old or (not is_list and v == _clean(old)):
            continue
        changed[key] = {"ia": "\n".join(old) if isinstance(old, list) else (old or ""),
                        "damien": "\n".join(v) if is_list else v}
        d[key] = v
    if not changed:
        return ""
    if kind == "authority_outreach" and PAID.search(d.get("message", "") + " " + d.get("objet", "")):
        return ("Message refusé : il évoque une contrepartie ou un lien payant (interdit par Google). "
                "Corrige-le et revalide.")
    if kind == "content_brief" and ("mot_cle_principal" in changed or "angle" in changed):
        d["en_bref"] = ""  # le résumé de l'IA ne correspond plus : on affiche la justification à la place
    if kind == "article_draft" and d.get("pret_a_coller"):
        pk = dict(d["pret_a_coller"])
        reg = dict(pk.get("reglages") or {})
        if "meta_title" in changed:
            reg["title"] = d["meta_title"]
            reg["og_title"] = d["meta_title"]
        if "meta_description" in changed:
            reg["meta_description"] = d["meta_description"]
        pk["reglages"] = reg
        d["pret_a_coller"] = pk
    d["modifie_par_damien"] = (d.get("modifie_par_damien") or {}) | changed \
        if isinstance(d.get("modifie_par_damien"), dict) else changed
    db.update_payload(p["id"], d)
    _log(db, p, changed)
    return ""


def _rules(db: Database, p: dict, form: dict) -> str:
    """Règles Google : décochées = écartées (avec la raison), texte corrigé = règle retouchée."""
    if "regles_revue" not in form:
        return ""
    d = dict(p["payload"])
    keep = {int(v) for k, v in form.multi_items() if k == "garder"} if hasattr(form, "multi_items") \
        else set(form.get("_garder", []))
    regles, ecartees, changed = [], list(d.get("ecartees", [])), {}
    for i, r in enumerate(d.get("regles", [])):
        txt = _clean(form.get(f"regle_{i}")) or r["regle"]
        if i not in keep:
            ecartees.append({"regle": r["regle"], "raison": _clean(form.get(f"raison_{i}"))})
            continue
        if txt != r["regle"]:
            changed[f"regle {i + 1}"] = {"ia": r["regle"], "damien": txt}
            r = r | {"regle": txt, "id": ""}
        regles.append(r)
    if len(regles) == len(d.get("regles", [])) and not changed:
        return ""
    d.update(regles=regles, ecartees=ecartees)
    if changed:
        d["modifie_par_damien"] = changed
        _log(db, p, changed)
    db.update_payload(p["id"], d)
    return ""

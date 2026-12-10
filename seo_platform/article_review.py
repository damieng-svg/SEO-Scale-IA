"""Deux contrôles qui complètent le Relecteur Google sur les articles.

1. Deuxième avis par Gemini : un autre modèle relit l'article et la relecture de Claude. Les désaccords et les
   oublis sont montrés à Damien (jamais corrigés automatiquement : c'est lui qui tranche).
2. Relecture de la page publiée : contrôles HTML (encadré, bloc auteur, données structurées, images) et revue
   visuelle des captures mobiles de PageSpeed Insights (premier écran et page entière) par Claude.
"""
from __future__ import annotations

import base64
import io
import json
import re

from . import costs
from .agents.schemas import SecondOpinion, VisualReview

GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

SECOND_SYSTEM = (
    "Tu es un second relecteur, indépendant, chargé de contrôler un article de blog de seo-avocat.fr (agence SEO "
    "réservée aux avocats) au regard des règles de Google sur le contenu utile et des notes des évaluateurs de "
    "Google (besoin satisfait, qualité de la page). Un premier relecteur (une autre IA) a déjà donné son avis. "
    "Ton rôle : dire où tu n'es pas d'accord avec lui et ce qu'il a oublié, en citant le passage exact. "
    "N'invente pas de désaccord pour exister : s'il a raison, dis-le. Réponds en français, en JSON uniquement.")

SECOND_SCHEMA = {
    "type": "object",
    "properties": {
        "accord_global": {"type": "boolean"},
        "besoin_satisfait": {"type": "string", "enum": ["echec", "faible", "moyen", "eleve", "total"]},
        "qualite_page": {"type": "string", "enum": ["tres_faible", "faible", "moyenne", "elevee", "tres_elevee"]},
        "synthese": {"type": "string"},
        "desaccords": {"type": "array", "items": {"type": "object", "properties": {
            "sujet": {"type": "string"}, "premier_relecteur": {"type": "string"},
            "second_avis": {"type": "string"}, "extrait": {"type": "string"}},
            "required": ["sujet", "premier_relecteur", "second_avis", "extrait"]}},
        "oublis": {"type": "array", "items": {"type": "object", "properties": {
            "probleme": {"type": "string"}, "extrait": {"type": "string"},
            "gravite": {"type": "string", "enum": ["bloquant", "important", "mineur"]}},
            "required": ["probleme", "extrait", "gravite"]}},
    },
    "required": ["accord_global", "besoin_satisfait", "qualite_page", "synthese", "desaccords", "oublis"],
}


class GeminiReviewer:
    """Appel direct de l'API Gemini avec sortie JSON (même clé que le panel IA)."""

    def __init__(self, key: str, model: str):
        self.key, self.model = key, model

    def review(self, system: str, prompt: str) -> dict:
        import httpx

        r = httpx.post(GEMINI_API.format(model=self.model), headers={"x-goog-api-key": self.key}, timeout=180,
                       json={"systemInstruction": {"parts": [{"text": system}]},
                             "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                             "generationConfig": {"responseMimeType": "application/json",
                                                  "responseJsonSchema": SECOND_SCHEMA, "temperature": 0.2}})
        r.raise_for_status()
        data = r.json()
        u = data.get("usageMetadata") or {}
        costs.track("gemini", self.model, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0), 0,
                    "Deuxième avis (Gemini)")
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0) if m else text)


def second_opinion(ctx, article: dict, revue: dict) -> dict | None:
    """Deuxième avis sur l'article : désaccords avec le Relecteur Google et oublis. None si Gemini n'est pas branché."""
    reviewer = getattr(ctx, "second_reviewer", None)
    if reviewer is None:
        return None
    first = {"besoin_satisfait": revue.get("besoin_satisfait"), "qualite_page": revue.get("qualite_page"),
             "synthese": revue.get("synthese"), "comparaison": revue.get("comparaison"),
             "points": [{k: c.get(k) for k in ("regle_id", "statut", "gravite", "extrait", "constat")}
                        for c in revue.get("criteres", []) if c["statut"] != "non_applicable"]}
    prompt = ("## Avis du premier relecteur\n" + json.dumps(first, ensure_ascii=False)
              + "\n\n## Article (après corrections)\n" + json.dumps(
                  {k: article.get(k) for k in ("titre_h1", "meta_title", "meta_description", "chapo", "corps_html",
                                               "faq", "sources", "signature_auteur")}, ensure_ascii=False)[:60000])
    try:
        raw = reviewer.review(SECOND_SYSTEM, prompt)
        out = SecondOpinion.model_validate(raw).model_dump()
    except Exception as exc:  # noqa: BLE001 - le deuxième avis ne bloque jamais l'article
        ctx.log(f"Deuxième avis Gemini indisponible ({exc})")
        return {"erreur": str(exc)[:200]}
    out["ecart_notes"] = (out["besoin_satisfait"] != revue.get("besoin_satisfait")
                          or out["qualite_page"] != revue.get("qualite_page"))
    return out


# ---- Relecture de la page publiée --------------------------------------------------------

def html_checks(html: str, draft: dict) -> list[str]:
    """Ce qui doit se retrouver sur la page en ligne, vérifié dans le HTML."""
    low = html.lower()
    out = []
    if "encadre-analyse" not in low:
        out.append("l'encadré « analyse offerte » n'est pas sur la page")
    if "bloc-auteur" not in low:
        out.append("le bloc auteur n'est pas sur la page")
    if '"blogposting"' not in low.replace(" ", ""):
        out.append("les données structurées BlogPosting ne sont pas dans le code de la page")
    h1 = re.findall(r"<h1\b[^>]*>(.*?)</h1>", html, re.S | re.I)
    if len(h1) != 1:
        out.append(f"{len(h1)} titre(s) H1 sur la page (il en faut un seul)")
    expected = len(draft.get("images") or [])
    body = re.sub(r"<(nav|header|footer)\b.*?</\1>", "", html, flags=re.S | re.I)
    imgs = re.findall(r"<img\b[^>]*>", body, re.I)
    if expected and len(imgs) < expected:
        out.append(f"{len(imgs)} image(s) dans l'article pour {expected} visuel(s) prévu(s)")
    no_alt = [i for i in imgs if not re.search(r'\balt=["\'][^"\']+["\']', i, re.I)]
    if no_alt:
        out.append(f"{len(no_alt)} image(s) sans texte alternatif")
    return out


def _slices(data_url: str, max_h: int = 1800, limit: int = 4) -> list[str]:
    """Découpe une capture très haute en morceaux lisibles (JPEG base64)."""
    raw = base64.b64decode(data_url.split(",", 1)[-1])
    try:
        from PIL import Image
    except ImportError:
        return [base64.b64encode(raw).decode()]
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    out = []
    for top in range(0, img.height, max_h):
        buf = io.BytesIO()
        img.crop((0, top, img.width, min(img.height, top + max_h))).save(buf, "JPEG", quality=80)
        out.append(base64.b64encode(buf.getvalue()).decode())
        if len(out) == limit:
            break
    return out


def visual_review(ctx, url: str, draft: dict) -> dict | None:
    """Captures mobiles de PageSpeed relues par Claude : premier écran, encadré visible, visuels, lisibilité."""
    ps = getattr(ctx, "pagespeed", None)
    if ps is None or not hasattr(ps, "screenshots"):
        return None
    try:
        shots = ps.screenshots(url)
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"Relecture visuelle impossible ({exc})")
        return {"erreur": str(exc)[:200]}
    images = []
    if shots.get("premier_ecran"):
        images.append(("image/jpeg", _slices(shots["premier_ecran"], 4000, 1)[0]))
    if shots.get("page_entiere"):
        images += [("image/jpeg", s) for s in _slices(shots["page_entiere"])]
    if not images:
        return {"erreur": "PageSpeed n'a renvoyé aucune capture"}
    prompt = ("Captures de la page publiée, sur mobile : la première image est le premier écran, les suivantes la "
              "page entière de haut en bas. Article prévu : « " + draft.get("titre_h1", "") + " », visuels prévus : "
              + json.dumps([m.get("description") for m in draft.get("images", [])], ensure_ascii=False)
              + ". Juge ce qu'un avocat voit sur son téléphone : le titre et la réponse sont-ils visibles sans "
              "défiler ? l'encadré « Réserver mon analyse offerte » est-il visible et lisible ? les visuels sont-ils "
              "affichés et lisibles ? y a-t-il des éléments cassés, superposés, coupés, du texte trop petit, une "
              "fenêtre (cookies, chat) qui masque le contenu ? Cite ce que tu vois précisément.")
    out = ctx.llm.structured(system="Tu relis la mise en page mobile d'un article de seo-avocat.fr.", prompt=prompt,
                             schema=VisualReview, effort="low", max_tokens=3000, images=images)
    return out.model_dump() | {"captures": len(images)}

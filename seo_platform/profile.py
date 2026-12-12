"""Profil de l'agence : les faits business que le SEO Director doit connaître pour arbitrer.

Stocké en base (privé), modifiable dans le tableau de bord, jamais dans le code public.
"""
from __future__ import annotations

import json

from .analysis import DEFAULT_KEY_QUERIES
from .db import Database

DEFAULT_PROFILE: dict = {
    "capacite_mensuelle": 3,            # nouveaux cabinets signables par mois
    "taux_conversion": 0.33,            # analyses offertes -> signatures
    "panier": "Pack 9 mois à partir de 3 000 € TTC (cabinet local, 1 à 5 matières) ; national sur devis",
    "places_annoncees": "2 places par mois (le mois en cours s'affiche automatiquement sur le site)",
    "creneaux_pris": [],                # ["Droit de la famille — Lyon", ...]
    "conversions": "RDV cal.com (principal), puis WhatsApp et téléphone",
    "concurrents": ["Ourama", "Guilhem Delachapelle", "Avocat Service", "Minucci Tech", "Hendy"],
    "sites_concurrents": [],            # URL d'accueil des concurrents, pour la comparaison technique
    "requetes_cles": list(DEFAULT_KEY_QUERIES),  # requêtes « qui rapportent », suivies chaque jour
    "visibilite_ia": True,
    "temps_quotidien_min": 15,
    "articles_par_semaine": 2,          # nouveaux articles par semaine (règle de Damien, 2026-12-12)
    "notes": "",
}


def get_profile(db: Database) -> dict:
    raw = db.get_kv("agency_profile")
    return DEFAULT_PROFILE | (json.loads(raw) if raw else {})


def save_profile(db: Database, profile: dict) -> None:
    db.set_kv("agency_profile", json.dumps(profile, ensure_ascii=False))


def objectives(profile: dict) -> dict:
    """Objectifs dérivés : combien d'analyses offertes faut-il chaque mois ?"""
    cap = float(profile.get("capacite_mensuelle") or 0)
    conv = float(profile.get("taux_conversion") or 0) or 1
    return {
        "signatures_visees_par_mois": cap,
        "analyses_offertes_necessaires_par_mois": round(cap / conv),
    }


def profile_block(profile: dict) -> str:
    obj = objectives(profile)
    pris = profile.get("creneaux_pris") or []
    lines = [
        "## Profil business de SEO Scale (tenu à jour par Damien)",
        f"- Capacité : {profile['capacite_mensuelle']} nouveaux cabinets par mois maximum.",
        f"- Conversion : {profile['taux_conversion']:.0%} des analyses offertes deviennent clientes "
        f"→ il faut environ {obj['analyses_offertes_necessaires_par_mois']} analyses offertes qualifiées par mois.",
        f"- Offre : {profile['panier']}.",
        f"- Annonce de rareté sur le site : « {profile['places_annoncees']} » (doit rester exacte).",
        "- Créneaux d'exclusivité déjà pris (matière — ressort) : "
        + (", ".join(pris) if pris else "aucun, toutes les matières et tous les ressorts sont ouverts."),
        f"- Conversions comptées : {profile['conversions']}.",
        f"- Requêtes « qui rapportent » suivies : {', '.join(profile.get('requetes_cles') or [])}.",
        f"- Concurrents à surveiller : {', '.join(profile.get('concurrents') or [])}.",
        f"- Visibilité dans les IA (ChatGPT, Mistral, AI Overviews) : {'dans le périmètre' if profile.get('visibilite_ia') else 'hors périmètre'}.",
        f"- Temps de Damien : {profile['temps_quotidien_min']} minutes par jour, pas plus.",
        f"- Rythme de publication fixé par Damien : {profile.get('articles_par_semaine', 2)} nouveaux articles par "
        "semaine (en plus des mises à jour), chacun avec un angle d'expérience et une justification. Le Content "
        "Strategist tient ce rythme automatiquement. Damien ne veut pas que les agents se limitent dans le temps : "
        "ce qui peut être lancé en parallèle l'est tout de suite.",
    ]
    if profile.get("notes"):
        lines.append(f"- Notes de Damien : {profile['notes']}")
    return "\n".join(lines)

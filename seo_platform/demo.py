"""Mode démonstration : faux Claude, fausse Search Console, faux site.

Sert à voir le tableau de bord sans aucune clé, et aux tests automatiques.
Toutes les données ci-dessous sont fictives.
"""
from __future__ import annotations

import random
from datetime import date

from .agents import schemas as s
from .sources.gsc import Row
from .sources.site import PageInfo

SITE = "https://www.example-agence.fr/"


class FakeSearchConsole:
    def __init__(self, seed: int = 1):
        self.seed = seed

    def query(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000,
              filters: dict | None = None) -> list[Row]:
        rnd = random.Random(f"{self.seed}-{start}")
        recent = end >= date.today().replace(day=1) or (date.today() - end).days < 10
        base = [
            ("agence seo avocat", "", 900, 2.8, 0.013),
            ("seo avocat", "", 800, 9.5 if recent else 6.0, 0.01),
            ("référencement avocat", "blog/referencement-avocat", 700, 22.0, 0.002),
            ("referencement avocat", "blog/referencement-avocat", 230, 21.0, 0.006),
            ("seo local avocat", "blog/referencement-local-avocat", 120, 19.0, 0.008),
            ("trouver des clients avocat", "blog/trouver-des-clients-avocat", 100, 11.0, 0.015),
            ("google my business avocat", "blog/google-my-business-avocat", 40, 10.0, 0.02),
            ("consultant seo avocat", "", 65, 12.5, 0.008),
            ("acquisition clients avocat", "blog/trouver-des-clients-avocat", 45, 10.4, 0.0),
            ("seo avocat", "blog/referencement-avocat", 150, 14.0, 0.0),
        ]
        rows = []
        for q, path, imp, pos, ctr in base:
            imp = int(imp * rnd.uniform(0.85, 1.15))
            if filters and filters.get("page") and filters["page"] not in SITE + path:
                continue
            rows.append(Row([q, SITE + path], round(imp * ctr), imp, ctr, pos))
        if dimensions == ["page"]:
            by_page: dict[str, list] = {}
            for r in rows:
                by_page.setdefault(r.keys[1], []).append(r)
            rows = [Row([page], sum(x.clicks for x in rs), sum(x.impressions for x in rs),
                        sum(x.clicks for x in rs) / max(1, sum(x.impressions for x in rs)),
                        sum(x.position * x.impressions for x in rs) / max(1, sum(x.impressions for x in rs)))
                    for page, rs in by_page.items()]
        return rows


class FakeSite:
    def page(self, url: str) -> PageInfo | None:
        return PageInfo(url, "Agence SEO 100 % spécialisée pour les cabinets d'avocats",
                        "Un accompagnement SEO qui apporte de vrais clients aux cabinets d'avocats.",
                        "L'agence SEO qui remplit les cabinets d'avocats", 2400)

    def sitemap_urls(self) -> list[str]:
        return [SITE, SITE + "blog/referencement-avocat", SITE + "blog/referencement-local-avocat",
                SITE + "blog/trouver-des-clients-avocat", SITE + "blog/google-my-business-avocat"]


class FakeLLM:
    """Renvoie des réponses plausibles et fixes pour chaque format attendu."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def structured(self, *, system, prompt, schema, effort="high", max_tokens=32000):
        self.calls.append((schema.__name__, prompt))
        if schema.__name__ == "DirectorDaily":
            return _director_daily(schema, prompt)
        return CANNED[schema]()

    def run_agent(self, *, system, prompt, tools, handlers, finish_tool, max_turns=25, effort="high",
                  web_search=True):
        """Simule une enquête : quelques appels d'outils puis deux missions."""
        self.calls.append(("run_agent", prompt))
        handlers["search_console"]({"dimensions": ["query", "page"], "jours": 28, "filtre_requete": "avocat",
                                    "filtre_page": "", "limite": 50})
        handlers["lire_page"]({"url": SITE})
        handlers["historique"]({})
        handlers["confier_mission"]({
            "agent": "technical_seo", "type": "meta", "cible": SITE, "requete": "agence seo avocat",
            "consigne": "Mettre « agence SEO avocat » en tête et la promesse des dossiers signés.",
            "intention_commerciale": "forte",
            "justification_business": "Requête la plus commerciale du site, déjà en position 2,8 : chaque point de "
                                      "CTR gagné se traduit directement en demandes d'analyse offerte.",
            "impact_attendu": "CTR de 1,3 % à 5 % environ, soit +40 clics par mois.",
            "critere_succes": "CTR ≥ 4 % sur « agence seo avocat » à J+28, position stable.",
            "impact_commercial": 5, "impact_seo": 3, "urgence": 4, "facilite": 5, "confiance": 4,
            "risques": "Faible : seul le title change, retour arrière immédiat possible.",
            "cout_estime": "Quelques centimes d'API, 2 minutes de validation.",
            "recommandation": "Valider : gain rapide sur la requête qui amène des clients.",
        })
        handlers["confier_mission"]({
            "agent": "content_strategist", "type": "brief", "cible": "référencement avocat",
            "requete": "référencement avocat",
            "consigne": "Mise à jour du pilier existant, angle coût par dossier signé, pas de nouvelle page.",
            "intention_commerciale": "moyenne",
            "justification_business": "≈930 impressions en page 3 : le passage en page 1 amènerait des avocats en "
                                      "phase de comparaison, proches de l'analyse offerte.",
            "impact_attendu": "Position 22 → 10 en 8 semaines.",
            "critere_succes": "Position moyenne ≤ 15 sur « référencement avocat » à J+28.",
            "impact_commercial": 3, "impact_seo": 5, "urgence": 3, "facilite": 3, "confiance": 4,
            "risques": "Moyen : refonte d'un article déjà indexé, à garder sur la même URL.",
            "cout_estime": "≈0,50 € d'API, 10 minutes de relecture de l'article.",
            "recommandation": "Valider le brief, l'article suivra au prochain passage.",
        })
        return {
            "diagnostic": "La page d'accueil capte la requête la plus commerciale mais convertit mal l'impression en "
                          "clic ; le pilier « référencement avocat » est la principale réserve de visibilité. "
                          "Aucune donnée de rendez-vous n'est encore connectée.",
            "signaux": ["CTR 1,3 % en position 2,8 sur « agence seo avocat »",
                        "« référencement avocat » bloqué en page 3",
                        "Annonce « 2 places restantes pour 2026 » à mettre à jour avant le 1er janvier"],
            "nouveau_plan": DEMO_PLAN,
            "justification_plan": "Aucun plan n'était validé : ce plan concentre l'effort sur les requêtes qui "
                                  "amènent des cabinets prêts à réserver.",
        }


def _analyst():
    return s.AnalystReport(
        resume="La visibilité progresse (+ d'impressions) mais la position moyenne recule, surtout sur « seo avocat ». "
               "La page d'accueil est bien placée sur « agence seo avocat » mais son taux de clic est faible. "
               "« Référencement avocat » reste la plus grosse réserve de trafic, bloquée en page 3.",
        insights=[
            s.Insight(titre="Référencement avocat en page 3", constat="~930 impressions, position 22, 3 clics.",
                      impact="fort", action_recommandee="Enrichir et restructurer l'article pilier, renforcer le maillage."),
            s.Insight(titre="CTR faible sur « agence seo avocat »", constat="Position 2,8 mais CTR 1,3 % (attendu ~10 %).",
                      impact="fort", action_recommandee="Réécrire le title et la meta de la page d'accueil."),
            s.Insight(titre="Recul sur « seo avocat »", constat="Position 6,0 → 9,5 en 28 jours.",
                      impact="moyen", action_recommandee="Vérifier la cannibalisation avec l'article pilier."),
        ],
    )


def _meta():
    return s.MetaProposal(
        requete_cible="agence seo avocat",
        title="Agence SEO avocat : plus de dossiers signés, pas de clics",
        meta_description="Agence SEO dédiée aux cabinets d'avocats : référencement local, contenus validés par vous, "
                         "suivi des dossiers signés. Analyse offerte de 30 min.",
        justification="La requête est en position 2,8 : le title actuel n'affiche pas le mot-clé exact au début "
                      "ni de bénéfice concret. La meta ajoute la preuve (suivi des dossiers) et l'offre d'analyse.",
    )


def _plan():
    return s.ContentPlan(
        synthese="Priorité au pilier « référencement avocat » puis au SEO local.",
        idees=[
            s.ContentIdea(
                type="mise_a_jour", titre="Référencement avocat : le guide complet 2027",
                url_existante=SITE + "blog/referencement-avocat", mot_cle_principal="référencement avocat",
                mots_cles_secondaires=["seo avocat", "référencement site avocat", "visibilité avocat google"],
                intention="Un avocat qui veut comprendre comment être trouvé sur Google et ce que ça coûte.",
                angle="Le coût réel par dossier signé selon le levier (Google, annuaires, IA).",
                plan=["Pourquoi Google reste le premier canal", "Les 4 leviers", "Combien ça coûte vraiment",
                      "Ce que la déontologie permet", "Par où commencer"],
                maillage_interne=[SITE, SITE + "blog/referencement-local-avocat"],
                justification="≈930 impressions en position 22 : passer en page 1 multiplierait les clics.",
                priorite="haute"),
            s.ContentIdea(
                type="nouvel_article", titre="SEO avocat en droit de la famille : la méthode par ressort",
                url_existante="", mot_cle_principal="seo avocat droit de la famille",
                mots_cles_secondaires=["site avocat divorce", "avocat divorce google"],
                intention="Un avocat en droit de la famille qui veut plus de demandes locales.",
                angle="Exemple concret d'une page par matière et par ville.",
                plan=["Ce que cherchent les justiciables", "La page matière idéale", "Fiche Google", "Mesurer"],
                maillage_interne=[SITE + "blog/referencement-local-avocat"],
                justification="Décliner par matière soutient l'exclusivité par matière et par ressort.",
                priorite="moyenne"),
        ],
    )


def _article():
    return s.ArticleDraft(
        titre_h1="Référencement avocat : le guide complet 2027",
        slug="referencement-avocat",
        meta_title="Référencement avocat : guide, coûts et règles (2027)",
        meta_description="Comment un cabinet d'avocats devient visible sur Google : leviers, coût par dossier signé "
                         "et règles déontologiques. Guide pratique.",
        chapo="Être trouvé sur Google ne suffit pas : il faut être choisi puis appelé. Voici comment y parvenir "
              "dans le respect de vos règles professionnelles.",
        corps_html="<h2>Pourquoi Google reste le premier canal</h2><p>Lorsqu'un justiciable cherche un avocat, "
                   "il commence presque toujours par une recherche locale…</p><h2>Les 4 leviers</h2><ul><li>La fiche "
                   "Google Business Profile</li><li>Une page par domaine d'intervention</li><li>Des contenus utiles"
                   "</li><li>La réputation</li></ul><p>Vous êtes le meilleur avocat de Lyon ? Dites-le.</p>",
        faq=[s.FaqItem(question="Combien coûte le référencement d'un cabinet ?",
                       reponse="Comptez quelques centaines d'euros par mois pour un cabinet local.")],
        sources=["Règlement intérieur national (RIN), article 10"],
        points_a_verifier=["Formulation exacte de l'article 10 du RIN sur les mentions comparatives"],
    )


def _compliance():
    return s.ComplianceReport(
        verdict="a_corriger",
        synthese="Une phrase incite l'avocat à une mention comparative, à retirer avant publication.",
        problemes=[s.ComplianceIssue(
            extrait="Vous êtes le meilleur avocat de Lyon ? Dites-le.",
            regle="Interdiction des mentions comparatives (RIN, art. 10)",
            explication="Conseiller à un avocat de se présenter comme « le meilleur » l'exposerait à des poursuites.",
            correction_proposee="Mettez en avant des éléments objectifs : domaines d'intervention, expérience, ressort.",
            gravite="a_corriger")],
    )


def _audit():
    return s.TechAudit(resume="Deux points à corriger.", problemes=[
        s.TechIssue(url=SITE + "blog/google-my-business-avocat", probleme="Meta description de 190 caractères",
                    gravite="important", correction="Raccourcir à 150 caractères en gardant le mot-clé."),
    ])



DEMO_PLAN = """# Plan SEO T1 2027 — seo-avocat.fr

## Objectif business
9 analyses offertes qualifiées par mois → 3 signatures (capacité actuelle).

## Priorités
1. **Requêtes « agence / consultant SEO avocat »** : convertir la position déjà acquise (CTR, preuves, exclusivité).
2. **Pilier « référencement avocat »** : passer de la page 3 à la page 1 (mise à jour, pas de nouvelle page).
3. **Visibilité IA** : être cité quand un avocat demande « quelle agence SEO pour avocat ».

## Indicateurs
- Analyses offertes / mois, clics sur requêtes commerciales, position du pilier, citations IA.
"""


def _director_daily(schema, prompt):
    import re as _re

    ids = sorted({int(x) for x in _re.findall(r'"proposal_id": (\d+)', prompt)})
    return schema.model_validate({
        "titre_du_jour": "Convertir la position acquise avant de chercher du volume",
        "situation_generale": "Les impressions progressent mais la position moyenne recule, surtout sur « seo "
                              "avocat ». La requête la plus commerciale (« agence seo avocat ») est en position 2,8 "
                              "avec un CTR anormalement bas.",
        "point_objectifs": "Objectif : 9 analyses offertes par mois. Les rendez-vous cal.com ne sont pas encore "
                           "connectés : impossible de mesurer l'écart pour l'instant.",
        "actions_realisees": ["Analyse Search Console 28 j vs 28 j", "Lecture de la page d'accueil",
                              "Nouveau title / meta proposé pour la page d'accueil",
                              "Brief de mise à jour du pilier « référencement avocat »",
                              "Proposition de plan SEO T1 2027"],
        "problemes": ["Fait : CTR 1,3 % en position 2,8 sur « agence seo avocat ».",
                      "Hypothèse : le title actuel ne met pas en avant l'exclusivité ni la garantie."],
        "opportunites": ["« référencement avocat » : ≈930 impressions en page 3, réserve de trafic qualifié.",
                         "Visibilité IA : aucune agence citée de façon stable sur « agence SEO avocat »."],
        "actions_prioritaires": [
            {"action": "Nouveau title de la page d'accueil", "pourquoi": "Gain de clics immédiat sur la requête la plus commerciale.", "score": 17.6},
            {"action": "Mise à jour du pilier « référencement avocat »", "pourquoi": "Principale réserve de visibilité qualifiée.", "score": 13.6},
            {"action": "Valider le plan T1", "pourquoi": "Il fixe le cap des 3 prochains mois.", "score": 12.0}],
        "validations": ["Plan SEO T1 (~5 min)", "Title de la page d'accueil (~2 min)",
                        "Brief « référencement avocat » (~4 min)"],
        "objectifs_demain": ["Rédiger l'article si le brief est validé",
                             "Mesurer le CTR de la page d'accueil 14 jours après publication du title"],
        "revue": [{"proposal_id": i, "garder": True, "note": "Utile : appuyé sur les données et aligné sur le plan.",
                   "minutes": 3} for i in ids],
    })


CANNED = {
    s.AnalystReport: _analyst, s.MetaProposal: _meta, s.ContentPlan: _plan, s.ArticleDraft: _article,
    s.ComplianceReport: _compliance, s.TechAudit: _audit,
}

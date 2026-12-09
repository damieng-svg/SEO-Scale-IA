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

    def query(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000) -> list[Row]:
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
            rows.append(Row([q, SITE + path], round(imp * ctr), imp, ctr, pos))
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
        return CANNED[schema]()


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


def _director():
    return s.DirectorBrief(
        titre_du_jour="Mercredi : 2 leviers rapides sur la page d'accueil et le pilier",
        resume="Les agents ont analysé 28 jours de Search Console. Les impressions montent, mais la position moyenne "
               "recule sur « seo avocat ». Deux actions à fort impact sont prêtes : un nouveau title pour la page "
               "d'accueil et la refonte de l'article « référencement avocat ».",
        alertes=["Recul de « seo avocat » : position 6,0 → 9,5"],
        priorites=[s.Priority(titre="Page d'accueil : title et meta", pourquoi="CTR 1,3 % en position 2,8."),
                   s.Priority(titre="Pilier « référencement avocat »", pourquoi="Plus gros volume d'impressions non exploité.")],
        decisions_attendues=["Valider le nouveau title de la page d'accueil", "Valider le brief du pilier"],
    )


CANNED = {
    s.AnalystReport: _analyst, s.MetaProposal: _meta, s.ContentPlan: _plan, s.ArticleDraft: _article,
    s.ComplianceReport: _compliance, s.TechAudit: _audit, s.DirectorBrief: _director,
}

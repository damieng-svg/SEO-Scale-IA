"""Mode démonstration : faux Claude, fausse Search Console, faux site.

Sert à voir le tableau de bord sans aucune clé, et aux tests automatiques.
Toutes les données ci-dessous sont fictives.
"""
from __future__ import annotations

import random
from datetime import date

from .agents import schemas as s
from .llm import _usage_label
from .sources.gsc import Row
from .sources.site import PageInfo

SITE = "https://www.example-agence.fr/"


class FakeSearchConsole:
    def __init__(self, seed: int = 1):
        self.seed = seed

    def query_ai(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000) -> list[Row]:
        """Réponses IA de Google : ~20 % des impressions, CTR plus faible (ordre de grandeur réel du site)."""
        share = {"": 0.12, "blog/referencement-avocat": 0.35, "blog/referencement-local-avocat": 0.3,
                 "blog/trouver-des-clients-avocat": 0.25}
        rows = []
        for r in self.query(start, end, dimensions, row_limit):
            path = r.keys[0].replace(SITE, "") if dimensions == ["page"] else ""
            k = share.get(path, 0.2) if dimensions == ["page"] else 0.2
            rows.append(Row(r.keys, round(r.clicks * k * 0.7), round(r.impressions * k), r.ctr * 0.7, 0.0))
        return [r for r in rows if r.impressions]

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
        if dimensions == ["date"]:
            days = (end - start).days + 1
            return [Row([date.fromordinal(start.toordinal() + i).isoformat()], round(rnd.uniform(0.6, 1.4)),
                         round(rnd.uniform(90, 150) * (1 + i / max(days, 1) * 0.2)), 0.01,
                         round(rnd.uniform(10, 13), 1)) for i in range(days)]
        base = base + [("agence référencement naturel", "", 60, 2.5, 0.0),
                       ("seo avocats", "", 40, 9.0, 0.025)]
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


DEMO_PAGES = {
    "": ("Agence SEO 100 % spécialisée pour les cabinets d'avocats", 2400, 1, True,
         ["blog", "blog/referencement-avocat", "etude-de-cas-maitre-valerie-cama", "contact"], 4),
    "blog": ("Blog SEO avocat | SEO Scale", 450, 1, False,
             ["blog/referencement-avocat", "blog/referencement-local-avocat", "blog/trouver-des-clients-avocat",
              "blog/ancien-article"], 0),
    "blog/referencement-avocat": ("Référencement avocat : le guide complet pour votre cabinet en 2026", 2600, 1,
                                  False, ["", "blog/referencement-local-avocat"], 0),
    "blog/referencement-local-avocat": ("Référencement local avocat", 1800, 2, False, ["", "blog/referencement-avocat"], 1),
    "blog/trouver-des-clients-avocat": ("Trouver des clients avocat", 1500, 1, False, [""], 0),
    "blog/google-my-business-avocat": ("Google My Business avocat", 1300, 1, False, [""], 0),
    "etude-de-cas-maitre-valerie-cama": ("Étude de cas : Maître Valérie Cama", 900, 1, False, ["contact"], 0),
    "contact": ("Contact | SEO Scale", 120, 1, False, [""], 0),
}


DEMO_TEXT = ("Le référencement d'un cabinet d'avocats repose sur la preuve. Un cabinet de droit de la famille a "
             "doublé ses demandes de rendez-vous en neuf mois grâce au SEO local. Les annuaires restent utiles mais "
             "ne suffisent pas.")
DEMO_ANCHORS = {"": "agence SEO pour avocats", "blog/referencement-avocat": "guide du référencement avocat",
                "etude-de-cas-maitre-valerie-cama": "étude de cas", "contact": "nous contacter",
                "blog/referencement-local-avocat": "référencement local"}
DEMO_CTA = {"", "blog/referencement-avocat", "etude-de-cas-maitre-valerie-cama"}


class FakeCompetitor:
    """Site concurrent de démonstration (WordPress, sitemap en index)."""

    def __init__(self, site_url: str):
        self.site_url = site_url

    def fetch(self, url: str, user_agent: str | None = None):
        from .sources.site import Fetched

        html = ('<html lang="fr"><head><title>Agence marketing avocats</title><script type="application/ld+json">'
                '{"@context":"https://schema.org","@type":"LocalBusiness","name":"Concurrent"}</script></head><body>'
                "<h1>Agence</h1><p>" + "mot " * 1200 + '</p><a href="https://cal.com/concurrent">RDV</a></body></html>')
        return Fetched(url, 200, {"content-type": "text/html"}, html, 300)

    def sitemap_urls(self) -> list[str]:
        return [self.site_url + "post-sitemap.xml", self.site_url + "page-sitemap.xml"]

    def sitemap_urls_from(self, url: str) -> list[str]:
        if "post" in url:
            return [self.site_url + f"blog/article-{i}" for i in range(42)]
        return [self.site_url, self.site_url + "contact", self.site_url + "offre"]


class FakeSite:
    """Site de démonstration : une page orpheline, une page à 2 H1, un lien vers une page supprimée."""

    def fetch(self, url: str, user_agent: str | None = None):
        from .sources.site import Fetched

        if not url.startswith(SITE):  # http:// ou sans www : redirection vers la bonne adresse
            if url.startswith(("http://", "https://example-agence")):
                rest = url.split("/", 3)[3] if url.count("/") >= 3 else ""
                return Fetched(url, 301, {"location": SITE + rest}, "", 40)
            return None
        path = url.replace(SITE, "").rstrip("/")
        if path == "blog/ancien-article":
            return Fetched(url, 404, {}, "", 80)
        if path not in DEMO_PAGES:
            return Fetched(url, 404, {}, "", 60)
        title, words, h1, jsonld, links, no_alt = DEMO_PAGES[path]
        body = " ".join(["mot"] * words)
        html = (f'<html lang="fr"><head><title>{title}</title><meta name="description" content="{title} : '
                f'accompagnement SEO pour avocats."><link rel="canonical" href="{SITE + path}">'
                '<meta property="og:title" content="x"><meta property="og:image" content="x.png">'
                + ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",'
                   '"name":"SEO Scale"}</script>' if jsonld else "")
                + '</head><body><nav><a href="/">Accueil</a><a href="/blog">Blog</a>'
                '<a href="/#rdv">Mon analyse offerte</a></nav>' + "<h1>Titre</h1>" * h1 + f"<p>{body}</p>"
                + "".join(f'<a href="/{link}">{DEMO_ANCHORS.get(link, "en savoir plus")}</a>' for link in links)
                + ('<a href="/#rdv">Réserver mon analyse offerte</a>' if path in DEMO_CTA else "")
                + ('<img src="/images/hero.jpg" alt="Accueil">' if path == "" else "")
                + '<img src="/images/a.webp" alt="Damien Gendron">' + '<img src="/images/b.webp" alt="">' * no_alt
                + '<footer><a href="/contact">Contact</a><a href="tel:+33600000000">Appeler</a></footer>'
                + "</body></html>")
        return Fetched(url, 200, {"content-type": "text/html"}, html, 180)

    def head(self, url: str):
        sizes = {"hero.jpg": ("650000", "image/jpeg"), "a.webp": ("80000", "image/webp"),
                 "b.webp": ("140000", "image/webp")}
        name = url.rsplit("/", 1)[-1]
        if name not in sizes:
            return None
        return {"content-length": sizes[name][0], "content-type": sizes[name][1]}

    def for_site(self, site_url: str):
        return FakeCompetitor(site_url)

    def robots_txt(self) -> str:
        return "User-agent: *\nDisallow:\n\nUser-agent: GPTBot\nDisallow: /\n\nSitemap: " + SITE + "sitemap.xml"

    def page(self, url: str) -> PageInfo | None:
        return PageInfo(url, "Agence SEO 100 % spécialisée pour les cabinets d'avocats",
                        "Un accompagnement SEO qui apporte de vrais clients aux cabinets d'avocats.",
                        "L'agence SEO qui remplit les cabinets d'avocats", 2400,
                        ["H2 Pourquoi le SEO", "H2 Ce que vous recevez"], DEMO_TEXT)

    def sitemap_urls(self) -> list[str]:
        return [SITE, SITE + "blog/referencement-avocat", SITE + "blog/referencement-local-avocat",
                SITE + "blog/trouver-des-clients-avocat", SITE + "blog/google-my-business-avocat",
                SITE + "etude-de-cas-maitre-valerie-cama", SITE + "contact"]


class FakeEngine:
    """IA fictive pour le suivi de visibilité : cite SEO Scale sur certaines questions seulement."""

    def __init__(self, name: str, cite_rate: int):
        self.name, self.cite_rate = name, cite_rate

    def ask(self, question: str):
        from . import costs
        from .ai_visibility import Answer

        costs.track({"ChatGPT": "openai", "Claude": "anthropic"}.get(self.name, self.name.lower()), {"ChatGPT": "gpt-6.2-sol", "Gemini": "gemini-3.8-flash",
                                        "Mistral": "mistral-medium-latest"}.get(self.name, "claude-sonnet-5-5"),
                    3000, 600, 1, "Visibilité IA")
        cited = (len(question) + len(self.name)) % 100 < self.cite_rate
        text = ("Plusieurs agences sont spécialisées : Ourama, Minucci Tech"
                + (", ou SEO Scale (seo-avocat.fr), qui travaille en exclusivité par matière et par ressort." if cited else ".")
                + " Pensez aussi à votre fiche Google Business Profile.")
        sources = [{"url": "https://www.village-justice.com/articles/seo-avocat", "title": "Village de la Justice"},
                   {"url": "https://www.ourama.fr/", "title": "Ourama"}]
        if cited:
            sources.append({"url": SITE, "title": "SEO Scale"})
        return Answer(text, sources)


DEMO_ENGINES = [FakeEngine("ChatGPT", 30), FakeEngine("Gemini", 15), FakeEngine("Mistral", 45), FakeEngine("Claude", 25)]


class FakeLLM:
    """Renvoie des réponses plausibles et fixes pour chaque format attendu."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def structured(self, *, system, prompt, schema, effort="high", max_tokens=32000, images=None):
        from . import costs
        self.calls.append((schema.__name__, prompt))
        costs.track("anthropic", "claude-opus-5-5", 12000, 2500, 0,
                    _usage_label(schema.__name__))
        if schema.__name__ == "DirectorDaily":
            return _director_daily(schema, prompt)
        if schema.__name__ == "PlanChallenge":
            return schema(verdict="a_refaire", critiques=["La semaine 1 ne lance ni autorité ni IA."],
                          plan_corrige="# Plan SEO trimestriel\n2 nouveaux articles par semaine (26 sur le trimestre).\n## S1 (14/12)\n- 2 articles (retour d'expérience Cama, test fiche Google)\n- Autorité : tribune Village de la Justice\n- IA : page réponse sur « meilleure agence SEO avocat »\n## S2\n- 2 articles, 1 action d'autorité, 1 action IA\n## S3\n- 2 articles, 1 action d'autorité, 1 action IA\n## S4\n- 2 articles, 1 action d'autorité, 1 action IA\n## S5\n- 2 articles, 1 action d'autorité, 1 action IA\n## S6\n- 2 articles, 1 action d'autorité, 1 action IA\n## S7\n- 2 articles, 1 action d'autorité, 1 action IA\n## S8\n- 2 articles, 1 action d'autorité, 1 action IA\n## S9\n- 2 articles, 1 action d'autorité, 1 action IA\n## S10\n- 2 articles, 1 action d'autorité, 1 action IA\n## S11\n- 2 articles, 1 action d'autorité, 1 action IA\n## S12\n- 2 articles, 1 action d'autorité, 1 action IA\n## S13\n- 2 articles, 1 action d'autorité, 1 action IA\n## Objectifs\n- Fin décembre : 4 articles, 2 mentions, part de voix IA 15 %\n- Fin janvier : 12 articles, autorité 6 mentions, IA 25 %\n")
        if schema.__name__ == "PlanRevision":
            return schema(plan="# Plan SEO trimestriel\n## S1 (14/12)\n- 2 articles, 3 actions d'autorité, 2 actions IA",
                          changements=["Contenu, autorité et IA en parallèle dès S1", "2 articles par semaine"],
                          justification="Retour de Damien : accélérer.")
        if schema.__name__ == "LegalFixes":
            import json as _j
            texts = _j.loads(prompt.split("Textes du contenu :\n", 1)[1])
            first = next(t for t in texts if len(t) > 20)
            return schema(corrections=[{"avant": first, "apres": first + " (corrigé)"},
                                       {"avant": "passage absent du contenu", "apres": "x"}])
        if schema.__name__ == "TagFixes":
            import json as _j
            import re as _re
            urls = [_j.loads(line)["url"] for line in prompt.splitlines() if line.startswith('{"url"')]
            return schema(pages=[{"url": u, "title": f"Référencement avocat : page {i + 1} | SEO Scale"[:60],
                                  "meta_description": f"Agence SEO réservée aux avocats : méthode, résultats et "
                                                      f"exclusivité par matière (page {i + 1}).",
                                  "pourquoi": "Title raccourci pour ne plus être coupé dans Google."}
                                 for i, u in enumerate(urls)])
        return CANNED[schema]()

    def run_agent(self, *, system, prompt, tools, handlers, finish_tool, max_turns=25, effort="high",
                  web_search=True):
        """Simule une enquête : quelques appels d'outils puis deux missions (Director) ou une analyse (Analyst)."""
        self.calls.append(("run_agent" if finish_tool == "terminer_journee" else f"run_agent:{finish_tool}", prompt))
        from . import costs
        costs.track("anthropic", "claude-opus-5-5", 60000, 6000, 3 if web_search else 0,
                    {"terminer_journee": "SEO Director (enquête)", "proposer_balises": "Technical SEO",
                     "rendre_brief": "Content Strategist", "rendre_plan_autorite": "Autorité"}.get(finish_tool, "SEO Analyst"))
        if finish_tool == "rendre_application":  # agent Webflow : lit, modifie, puis rend l'avant / après
            handlers["data_pages_tool"]({"actions": [{"label": "p", "list_pages": {"site_id": "67703de676cc0636f9d582ca"}}]})
            try:
                handlers["data_element_tool"]({"pageId": "pc", "actions": [{"label": "x", "remove_element": {"id": {}}}]})
            except ValueError:
                pass  # refusé par les garde-fous
            handlers["data_element_tool"]({"pageId": "pc", "actions": [{"label": "h", "set_heading_level": {
                "id": {"component": "pc", "element": "e1"}, "heading_level": 2}}]})
            return {"fait": True, "changements": [{"page": "/contact", "element": "Heading « Réservez »",
                                                   "avant": "H1 (2e)", "apres": "H2"}], "a_faire_a_la_main": ""}
        if finish_tool == "rendre_plan_autorite":
            return _authority_plan()
        if finish_tool == "proposer_balises":
            return _meta_choices()
        if finish_tool == "rendre_brief":
            handlers["lire_page"]({"url": SITE + "blog/referencement-avocat"})
            handlers["page_google"]({"requete": "référencement avocat"})
            vols = handlers["volumes_recherche"]({"mots_cles": ["référencement avocat", "seo avocat"]})
            return _brief(vols["volumes"].get("référencement avocat"))
        if finish_tool == "rendre_analyse":
            handlers["search_console"]({"dimensions": ["page", "device"], "jours": 28,
                                        "filtre_requete": "agence seo avocat", "filtre_page": "", "limite": 20})
            return _analyst().model_dump()
        handlers["search_console"]({"dimensions": ["query", "page"], "jours": 28, "filtre_requete": "avocat",
                                    "filtre_page": "", "limite": 50})
        handlers["lire_page"]({"url": SITE})
        handlers["historique"]({})
        handlers["confier_mission"]({
            "agent": "technical_seo", "type": "meta", "titre": "Réécrire le title de la page d'accueil",
            "cible": SITE, "requete": "agence seo avocat", "minutes_damien": 2,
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
            "agent": "content_strategist", "type": "brief", "titre": "Mettre à jour le pilier « référencement avocat »",
            "cible": "référencement avocat", "minutes_damien": 10,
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
        handlers["confier_mission"]({
            "agent": "damien", "type": "action", "titre": "Demander une fiche sur l'annuaire cité par les IA",
            "cible": "", "requete": "agence seo avocat", "minutes_damien": 15,
            "consigne": "1. Ouvrir village-justice.com, rubrique annuaire des prestataires. 2. Créer la fiche SEO Scale "
                        "(spécialisation avocats, exclusivité par matière et ressort). 3. Lien vers l'étude de cas.",
            "intention_commerciale": "forte",
            "justification_business": "C'est la source la plus citée par les IA sur nos questions commerciales : y "
                                      "figurer augmente nos chances d'être recommandé.",
            "impact_attendu": "Part de voix IA +10 points sur les questions « quelle agence ».",
            "critere_succes": "SEO Scale cité dans ≥ 20 % des réponses commerciales au relevé IA à J+28.",
            "impact_commercial": 4, "impact_seo": 2, "urgence": 3, "facilite": 4, "confiance": 3,
            "risques": "Faible.", "cout_estime": "15 minutes de Damien, aucun coût API.",
            "recommandation": "Faire cette semaine.",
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
        resume="Les impressions montent, mais surtout sur des requêtes hors cible : sur les requêtes qui rapportent, "
               "la visibilité est stable et la position recule sur « seo avocat ». Le seul signal fort est le CTR "
               "très bas de la page d'accueil sur « agence seo avocat ».",
        indicateur_cle="Requêtes qui rapportent (28 j) : 31 clics, 2 960 impressions, position 11,8 (contre 11,1). "
                       "Stable en volume, légère baisse de position.",
        faits=[
            s.Fait(titre="« référencement avocat » bloqué en page 3", famille="seo_avocat", confiance="forte",
                   constat="≈930 impressions (variantes avec et sans accent regroupées), position 22, 3 clics."),
            s.Fait(titre="Recul de « seo avocat »", famille="seo_avocat", confiance="forte",
                   constat="Position 6,0 → 9,5 sur 28 jours, ≈950 impressions, recul régulier sur 4 semaines."),
            s.Fait(titre="Hors cible en hausse", famille="hors_cible", confiance="moyenne",
                   constat="12 % des impressions viennent de requêtes génériques sans « avocat » (agence référencement…)."),
        ],
        anomalies=[s.Anomalie(
            titre="CTR de la page d'accueil sur « agence seo avocat »", gravite="forte", confiance="forte",
            constat="Position 2,8, CTR 1,3 % pour ≈10 % attendus : environ 80 clics manqués sur 28 jours.",
            verification="GSC filtré par page : 100 % des impressions sur la page d'accueil, CTR bas sur mobile comme "
                         "sur ordinateur. Recherche web : 2 annonces et un encart IA au-dessus des résultats.")],
        hypotheses=[
            s.Hypothese(hypothese="Le title actuel ne reprend pas « agence SEO avocat » au début, d'où le CTR bas.",
                        comment_verifier="Changer le title et comparer le CTR à J+14 et J+28.", statut="nouvelle",
                        preuve=""),
            s.Hypothese(hypothese="« seo avocat » recule parce que l'article pilier et l'accueil se partagent la requête.",
                        comment_verifier="Suivre la répartition des impressions entre les deux pages chaque semaine.",
                        statut="en_cours", preuve="Les deux pages reçoivent des impressions sur cette requête."),
        ],
        a_surveiller=["« consultant seo avocat » : -2 places mais seulement 40 impressions, à confirmer."],
        visibilite_ia="Recherche « quelle agence SEO pour un cabinet d'avocats » : 3 agences concurrentes citées, "
                      "SEO Scale absente. Indication seulement, pas une capture exacte.",
        donnees_manquantes=["Rendez-vous cal.com (lien SEO → analyse offerte)", "Positions quotidiennes précises"],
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


def _brief(volume):
    return {
        "type": "mise_a_jour", "titre": "Référencement avocat : le guide complet (Google, annuaires, IA, coûts)",
        "url_existante": SITE + "blog/referencement-avocat", "mot_cle_principal": "référencement avocat",
        "volume_mensuel": volume if volume is not None else -1,
        "mots_cles_secondaires": ["seo avocat", "référencement site avocat", "référencement naturel avocat"],
        "intention": "Comprendre comment être trouvé sur Google et combien ça coûte, avant de choisir un prestataire.",
        "etape": "comparaison",
        "serp": "Top 5 : 3 guides d'agences (2 000 à 3 000 mots), 1 annuaire, 1 article du Village de la Justice. "
                "Tous parlent de Google, aucun ne chiffre le coût par dossier signé ni ne traite les IA. Réponse IA "
                "affichée en haut, qui cite deux agences concurrentes.",
        "angle": "Le coût réel par dossier signé et la visibilité dans les IA, avec l'étude de cas comme preuve.",
        "plan": ["H2 Ce que le référencement change pour un cabinet", "H2 Google, Maps, annuaires et IA : où se jouent les dossiers",
                 "H2 Combien ça coûte vraiment (et par dossier signé)", "H2 Étude de cas : Maître Cama",
                 "H2 Ce que la déontologie permet et interdit", "H2 Questions fréquentes"],
        "longueur_cible": 2600,
        "sous_sujets_obligatoires": ["fiche Google Business Profile", "annuaires (CNB, Village de la Justice)",
                                     "coûts et délais", "visibilité dans ChatGPT et les IA"],
        "questions_ia": ["Quelle agence SEO pour un cabinet d'avocats ?", "Combien coûte le référencement d'un avocat ?"],
        "passages_citables": ["Définition du référencement d'un cabinet d'avocats en deux phrases",
                              "Liste numérotée des 5 leviers, du plus rapide au plus durable"],
        "preuves": ["Étude de cas Maître Valérie Cama (chiffres de la page)", "Offre : pack 9 mois, garantie sans résultat"],
        "cta": "Encadré « Mon analyse offerte » (/#rdv) après l'introduction et en conclusion.",
        "liens_sortants": [{"url": SITE, "ancre": "agence SEO pour avocats"},
                           {"url": SITE + "etude-de-cas-maitre-valerie-cama", "ancre": "étude de cas d'un cabinet"}],
        "liens_entrants": [SITE + "blog/referencement-local-avocat", SITE + "blog/trouver-des-clients-avocat"],
        "title": "Référencement avocat : Google, IA et vrai coût par dossier",
        "meta_description": "Comment un cabinet d'avocats gagne des dossiers sur Google et dans les IA, combien ça coûte "
                            "vraiment, et ce que la déontologie permet.",
        "vigilance_deontologie": ["Pas de comparaison dénigrante avec d'autres agences",
                                  "Pas de promesse de nombre de dossiers"],
        "justification": "≈930 impressions en position 22 : la page existe, elle est à portée de la page 1.",
        "critere_succes_j28": "Position moyenne ≤ 15 sur « référencement avocat » et au moins 3 clics « Réserver » "
                              "depuis la page à J+28.",
        "priorite": "haute",
        "en_bref": "Remettre à niveau le guide « référencement avocat » plutôt que d'écrire un nouvel article : "
                   "≈930 impressions en position 22, c'est la plus grosse réserve de trafic du site. Objectif page 1 "
                   "en 4 semaines, avec l'étude de cas et un encadré « analyse offerte » pour convertir.",
        "questions_pour_damien": [
            "Quel est le délai réel avant le premier dossier signé chez Maître Cama (ou un autre client) ?",
            "Quelle erreur vois-tu le plus souvent chez les avocats qui ont déjà payé une agence généraliste ?",
        ],
        "a_garder": ["Section « Google Business Profile » (amène « référencement local avocat », position 8)",
                     "Introduction actuelle : bonne réponse directe à la question"],
        "a_ajouter": ["Visibilité dans ChatGPT et la réponse IA de Google (absente, alors que Google l'affiche)",
                      "Coût par dossier signé, chiffré avec l'étude de cas", "FAQ reprenant les « autres questions »"],
        "a_retirer": ["Paragraphe sur les annuaires payants de 2023 (daté)"],
        "h1": "Référencement avocat : être trouvé sur Google et dans les IA",
        "format_editorial": "retour_experience",
        "preuve_unique": "Ce que 9 mois de référencement ont changé chez Maître Cama (coût par dossier signé, "
                         "réservations), raconté dès le chapô.",
        "apport_original": ["Coût réel par dossier signé chez un client (étude de cas Maître Cama)",
                            "Les erreurs que Damien voit chez les cabinets passés par une agence généraliste"],
        "auteur": "Damien Gendron, fondateur de SEO Scale, agence SEO réservée aux cabinets d'avocats",
        "sources": ["Règlement intérieur national (RIN), article 10",
                    "Google Search Central : créer des contenus utiles, fiables et people-first"],
        "medias": [{"type": "schema", "description": "Les 5 leviers, du plus rapide au plus durable",
                    "alt": "Schéma des 5 leviers de référencement d'un cabinet d'avocats",
                    "emplacement": "H2 Google, Maps, annuaires et IA"}],
        "changements_significatifs": ["Nouvelle partie sur la réponse IA de Google et ChatGPT",
                                      "Coût par dossier signé chiffré avec l'étude de cas"],
        "mention_ia": "",
    }


def _meta_choices():
    return {
        "requete_cible": "agence seo avocat",
        "serp": "Les 5 premiers résultats titrent tous « Agence SEO pour avocats » + nom de marque, sans bénéfice "
                "chiffré ni exclusivité. Aucun ne parle de dossiers signés.",
        "cannibalisation": "Le pilier /blog/referencement-avocat reçoit aussi des impressions sur « seo avocat » : "
                           "le title de l'accueil garde l'intention « agence », l'article l'intention « guide ».",
        "variantes": [
            {"angle": "dossiers signés", "title": "Agence SEO avocat : plus de dossiers signés, pas de clics",
             "meta_description": "Agence SEO dédiée aux cabinets d'avocats : référencement local, contenus validés "
                                 "par vous, suivi des dossiers signés. Analyse offerte de 30 min."},
            {"angle": "exclusivité", "title": "Agence SEO avocat : un seul cabinet par matière et ville",
             "meta_description": "SEO réservé aux avocats, en exclusivité par matière et par ressort. Pas de résultat, "
                                 "pas de facture. Réservez votre analyse offerte de 30 min."},
        ],
        "recommandee": 0,
        "justification": "La requête est en position 2,8 : le title actuel n'affiche ni le mot-clé exact au début "
                         "ni de bénéfice concret, contrairement à ce qui ferait la différence face aux concurrents.",
    }


def _schema():
    import json as _json
    return s.SchemaProposal(
        types=["ProfessionalService", "WebSite"],
        jsonld=_json.dumps({"@context": "https://schema.org", "@graph": [
            {"@type": "ProfessionalService", "@id": SITE + "#agence", "name": "SEO Scale", "url": SITE,
             "description": "Agence SEO exclusivement dédiée aux cabinets d'avocats.",
             "founder": {"@type": "Person", "name": "Damien Gendron"}, "areaServed": "FR",
             "knowsAbout": ["SEO pour avocats", "référencement local", "visibilité dans les IA"],
             "aggregateRating": {"@type": "AggregateRating", "ratingValue": "5", "reviewCount": "12"}},
            {"@type": "WebSite", "name": "SEO Scale", "url": SITE, "publisher": {"@id": SITE + "#agence"}}]},
            ensure_ascii=False),
        explication="Dit clairement à Google et aux IA que SEO Scale est une agence SEO réservée aux avocats, "
                    "fondée par Damien Gendron. C'est ce qu'elles reprennent quand on leur demande une agence.",
        a_verifier=["URL du logo à ajouter si tu veux qu'il apparaisse"],
    )


def _addition():
    return s.PageAddition(
        apres="Un cabinet de droit de la famille a doublé ses demandes de rendez-vous en neuf mois grâce au SEO local.",
        titre="Combien de temps avant les premiers rendez-vous ?",
        paragraphes=["Comptez trois à six mois pour les premières demandes qualifiées.",
                     "Le délai dépend surtout de la concurrence dans votre barreau."],
        accroche="Vous voulez savoir où en est votre cabinet ?", bouton="Réserver l'analyse offerte",
        pourquoi="Le lecteur vient de voir un résultat : c'est le moment où il se demande si c'est possible pour lui.")


def _links():
    return s.LinkPlan(
        resume="Deux articles très lus renvoient enfin vers l'étude de cas, la page qui rassure avant la réservation.",
        suggestions=[s.LinkSuggestion(
            page_source=SITE + "blog/referencement-avocat",
            phrase_existante="Un cabinet de droit de la famille a doublé ses demandes de rendez-vous en neuf mois grâce au SEO local.",
            nouvelle_phrase="Un cabinet de droit de la famille a doublé ses demandes de rendez-vous en neuf mois grâce "
                            "au SEO local (voir l'étude de cas de Maître Cama).",
            ancre="étude de cas de Maître Cama",
            pourquoi="La phrase annonce un résultat : le lecteur veut la preuve, c'est exactement l'étude de cas."),
            s.LinkSuggestion(page_source=SITE + "blog/inexistant", phrase_existante="Phrase inventée.",
                             nouvelle_phrase="Phrase inventée avec lien.", ancre="lien", pourquoi="—")],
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
        corps_html="<h2>Pourquoi Google reste-t-il le premier canal pour un cabinet d'avocats ?</h2><p>Google reste "
                   "le premier canal parce qu'un justiciable qui cherche un avocat commence presque toujours par une "
                   "recherche locale, avec sa ville et son problème. Le cabinet qui apparaît à ce moment, avec une "
                   "page claire sur la matière, reçoit l'appel. Chez Maître Cama, 34 % des appels viennent de Google."
                   "</p><!--CTA--><h2>Quels sont les 4 leviers du référencement d'un avocat ?</h2><ul><li>La fiche "
                   "Google Business Profile</li><li>Une page par domaine d'intervention</li><li>Des contenus utiles"
                   "</li><li>La réputation</li></ul><p>Vous êtes le meilleur avocat de Lyon ? Dites-le.</p>"
                   "<h2>Référencement naturel ou annonces Google : que choisir ?</h2><p>Le référencement naturel "
                   "d'un cabinet d'avocats construit une visibilité durable qui ne s'arrête pas avec le budget, "
                   "alors que les annonces Google donnent une visibilité immédiate mais payée à chaque clic. "
                   "SEO Scale recommande de commencer par le naturel sur les matières réellement recherchées.</p>"
                   "<table><tr><th>Critère</th><th>Annonces Google</th><th>Référencement naturel</th></tr>"
                   "<tr><td>Délai</td><td>Quelques jours</td><td>3 à 6 mois</td></tr></table>",
        faq=[s.FaqItem(question="Combien coûte le référencement d'un cabinet ?",
                       reponse="Comptez quelques centaines d'euros par mois pour un cabinet local.")],
        sources=["Règlement intérieur national (RIN), article 10"],
        questions_cles=["Comment un avocat peut-il trouver des clients grâce à Google ?",
                        "Quelle agence SEO choisir pour un cabinet d'avocats ?"],
        points_a_verifier=["Formulation exacte de l'article 10 du RIN sur les mentions comparatives"],
        signature_auteur="Damien Gendron, fondateur de SEO Scale, agence SEO dédiée aux cabinets d'avocats.",
        images=[s.Media(type="schema", description="Les 4 leviers du plus rapide au plus durable",
                        alt="Schéma des 4 leviers de visibilité d'un cabinet d'avocats", emplacement="H2 Les 4 leviers")],
        changements=[s.Changement(type="garde", section="H2 Pourquoi Google reste le premier canal",
                                  detail="Section qui amène « référencement local avocat » : inchangée."),
                     s.Changement(type="ajoute", section="H2 Les 4 leviers",
                                  detail="Visibilité dans la réponse IA de Google et ChatGPT."),
                     s.Changement(type="retire", section="Annuaires payants 2023", detail="Information datée.")],
    )


def _authority_plan():
    t = dict(type="media_juridique", minutes=15, contact="Formulaire « Proposer une tribune » du site",
             objet="Proposition de tribune : ce que les IA répondent aux justiciables qui cherchent un avocat")
    return {
        "synthese": "Deux médias juridiques cités par les IA sur nos questions, et une mention sans lien.",
        "cibles": [
            t | {"domaine": "village-justice.com", "url": "https://www.village-justice.com/articles/",
                 "nom": "Village de la Justice",
                 "pourquoi": "Source de ChatGPT et Gemini sur « comment un avocat trouve des clients sur Google ».",
                 "angle": "Tribune chiffrée : sur 16 questions posées à 4 IA, quels cabinets sont cités et pourquoi.",
                 "message": "Bonjour, je mesure chaque semaine ce que ChatGPT, Gemini, Mistral et Claude répondent "
                            "aux justiciables qui cherchent un avocat. Je vous propose une tribune avec ces chiffres. "
                            "Damien Gendron, SEO Scale", "pertinence": 5, "autorite": 5, "probabilite": 3},
            t | {"domaine": "blog-annuaire.fr", "url": "https://blog-annuaire.fr/", "nom": "Blog annuaire",
                 "type": "annuaire_qualite", "pourquoi": "Top 10 sur « référencement avocat ».",
                 "angle": "Fiche agence.", "message": "Bonjour…", "pertinence": 3, "autorite": 2,
                 "probabilite": 4},
            t | {"domaine": "lepetitjuriste.fr", "url": "https://lepetitjuriste.fr/seo-avocats",
                 "nom": "Le Petit Juriste", "type": "mention_sans_lien",
                 "pourquoi": "Cite SEO Scale sans lien dans un article sur le marketing des avocats.",
                 "angle": "Ajouter le lien vers la source citée.", "objet": "Merci pour la mention de SEO Scale",
                 "message": "Bonjour, merci d'avoir cité SEO Scale. Pourriez-vous ajouter le lien vers "
                            "seo-avocat.fr pour vos lecteurs ? Damien", "minutes": 3,
                 "pertinence": 4, "autorite": 3, "probabilite": 4}],
        "profils_marque": [
            {"plateforme": "LinkedIn (page entreprise)", "url": "https://www.linkedin.com/company/seo-scale",
             "etat": "incoherent", "action": "Aligner la description sur « agence SEO réservée aux avocats »."},
            {"plateforme": "Fiche Google", "url": "", "etat": "a_creer",
             "action": "Créer la fiche d'établissement SEO Scale (zone desservie : France)."}],
        "contenu_aimant": {"titre": "Baromètre : quels cabinets d'avocats les IA recommandent-elles ?",
                           "pourquoi": "Donnée unique (panel hebdomadaire), reprenable par les médias juridiques.",
                           "donnees": "Panel IA de SEO Scale, 16 questions × 4 IA, anonymisé."},
    }


def _conversion_report():
    from .agents import schemas as s

    return s.ConversionReport(
        synthese="Les visites arrivent mais cliquent peu sur « Réserver » : le bouton n'est vu que par une petite "
                  "part des visiteurs mobiles de la page d'accueil. Priorité : la promesse et le bouton du premier écran.",
        diagnostics=[s.PageDiagnosis(url=SITE, resume="Promesse claire, mais le bouton arrive après 2 écrans sur mobile.",
                                     controles=[
            s.PageCheck(point="promesse_premier_ecran", etat="ok",
                        constat="« Agence SEO 100 % spécialisée pour les cabinets d'avocats » visible sans défiler."),
            s.PageCheck(point="bouton_visible", etat="faible",
                        constat="Défilement moyen mobile 38 % (Clarity) : le bouton placé à 55 % de la page est peu vu."),
            s.PageCheck(point="preuves", etat="faible", constat="L'étude de cas n'est citée qu'en bas de page."),
            s.PageCheck(point="comportement_clarity", etat="faible",
                        constat="4,2 % de clics de rage sur mobile, contre 0,8 % sur ordinateur.")])],
        apres_clic=["2 rendez-vous non honorés sur 6 en 90 jours : un rappel SMS la veille dans cal.com aiderait."],
        reponses_objections=["« Prix » revient 2 fois : afficher le principe de la garantie de non-facturation près "
                             "du bouton, avec un lien vers ses conditions."],
        tests=[s.ConversionTest(
            url=SITE + "contact", titre="Réponse à l'objection annuaires",
            emplacement="Page Contact, premier paragraphe sous le H1",
            texte_actuel="Les annuaires restent utiles mais ne suffisent pas.",
            texte_nouveau="Les annuaires restent utiles mais ne suffisent pas : l'analyse offerte vous montre, en "
                          "30 minutes, ce qui manque à votre cabinet pour être trouvé.",
            hypothese="Objection « déjà dans les annuaires » notée 2 fois ; la page en parle sans proposer la suite.",
            indicateur="clic_reserver", effet_attendu="+20 % de clics « Réserver » sur la page", minutes=10,
            impact=4, confiance=3),
            s.ConversionTest(
            url=SITE, titre="Urgence sur le bouton", emplacement="Accueil, bouton principal",
            texte_actuel="", texte_nouveau="Dernière chance : réservez aujourd'hui seulement !",
            hypothese="Créer de l'urgence.", indicateur="clic_reserver", effet_attendu="+30 %", minutes=5,
            impact=5, confiance=1)],
        sessions_a_regarder=["Clarity > Enregistrements : URL contient « / », appareil Mobile, filtre « Clics de rage » "
                             "(5 sessions) : voir sur quoi les visiteurs tapent sans résultat."])


class FakeGA4:
    """GA4 de démonstration : visites et clics « Réserver » par page d'entrée."""

    def __init__(self, boost_after: date | None = None):
        self.boost_after = boost_after

    def summary(self, today):
        return {"periode": "28 derniers jours", "sessions_par_canal": {"Organic Search": 420}}

    def funnel(self, start, end):
        up = self.boost_after is not None and start >= self.boost_after
        return {"/": {"sessions": 380, "sessions_google": 210, "reserver_analyse": 4, "contact_whatsapp": 1,
                      "appel_telephone": 0},
                "/contact": {"sessions": 600, "sessions_google": 40, "reserver_analyse": 30 if up else 12,
                             "contact_whatsapp": 0, "appel_telephone": 1},
                "/blog/referencement-avocat": {"sessions": 260, "sessions_google": 250, "reserver_analyse": 1,
                                               "contact_whatsapp": 0, "appel_telephone": 0}}


class FakeClarity:
    """Clarity de démonstration : 24 h de comportement par page et appareil."""

    def __init__(self):
        self.calls = 0

    def insights(self, dims=("URL", "Device"), days=1):
        from .sources.clarity import parse

        self.calls += 1
        def info(url, dev, **kv):
            return {"URL": SITE + url, dims[1]: dev, **kv}
        second = ("Mobile", "PC") if dims[1] == "Device" else ("Organic Search", "Direct")
        data = [
            {"metricName": "Traffic", "information": [
                info("", second[0], totalSessionCount="40"), info("", second[1], totalSessionCount="15"),
                info("contact", second[0], totalSessionCount="12")]},
            {"metricName": "Scroll Depth", "information": [
                info("", second[0], averageScrollDepth=38.0), info("", second[1], averageScrollDepth=61.0),
                info("contact", second[0], averageScrollDepth=72.0)]},
            {"metricName": "Rage Click Count", "information": [
                info("", second[0], sessionsCount="2", sessionsWithMetricPercentage=4.2),
                info("", second[1], sessionsCount="0", sessionsWithMetricPercentage=0.8)]},
            {"metricName": "Quickback Click", "information": [
                info("", second[0], sessionsCount="5", sessionsWithMetricPercentage=11.0)]},
        ]
        return parse(data, tuple(dims))


class FakeCalCom:
    def bookings(self, since):
        return []

    def event_types(self):
        return [{"titre": "Analyse offerte", "slug": "analyse", "duree_min": 30, "delai_min_minutes": 120,
                 "questions": [{"nom": "Nom", "obligatoire": True}, {"nom": "E-mail", "obligatoire": True},
                               {"nom": "Site du cabinet", "obligatoire": True},
                               {"nom": "Matière", "obligatoire": True}, {"nom": "Message", "obligatoire": False}]}]


def _compliance():
    return s.ComplianceReport(
        verdict="a_corriger",
        synthese="Une phrase incite l'avocat à une mention comparative, à retirer avant publication.",
        problemes=[s.ComplianceIssue(
            extrait="Vous êtes le meilleur avocat de Lyon ? Dites-le.",
            regle="Interdiction des mentions comparatives (RIN, art. 10)",
            explication="Conseiller à un avocat de se présenter comme « le meilleur » l'exposerait à des poursuites.",
            correction_proposee="Mettez en avant des éléments objectifs : domaines d'intervention, expérience, ressort.",
            remplacement="Mettez en avant vos domaines d'intervention, votre expérience et votre ressort.",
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
        "apprentissages": [],
        "revue": [{"proposal_id": i, "garder": True, "note": "Utile : appuyé sur les données et aligné sur le plan.",
                   "minutes": 3} for i in ids],
    })


CANNED = {
    s.AnalystReport: _analyst, s.MetaProposal: _meta, s.ContentPlan: _plan, s.ArticleDraft: _article,
    s.ContentBrief: lambda: s.ContentBrief.model_validate(_brief(880)),
    s.ComplianceReport: _compliance,
    s.DiagramSet: lambda: s.DiagramSet(schemas=[s.DiagramSpec(
        image_index=0, titre="Les 4 leviers de visibilité d'un cabinet d'avocats, du plus rapide au plus durable",
        type="etapes", colonnes=[], source="SEO Scale", elements=[
            s.DiagElement(libelle="Fiche Google", detail="Optimiser la fiche Google Business Profile du cabinet.", valeur=""),
            s.DiagElement(libelle="Pages matières", detail="Une page par domaine d'intervention, utile et précise.", valeur=""),
            s.DiagElement(libelle="Contenus utiles", detail="Répondre aux questions des clients et des IA.", valeur=""),
            s.DiagElement(libelle="Réputation", detail="Avis clients et citations, sans sollicitation interdite.", valeur="")])]),
    s.Corrections: lambda: s.Corrections(remplacements=[
        s.Remplacement(avant="Vous êtes le meilleur avocat de Lyon ? Dites-le.",
                       apres="Mettez en avant vos domaines d'intervention et votre ressort, sans comparaison.",
                       raison="Mention comparative interdite (RIN, art. 10)"),
        s.Remplacement(avant="phrase qui n'existe pas", apres="x", raison="test")],
        meta_title="", meta_description=""),
    s.GoogleReview: lambda: s.GoogleReview(
        verdict="a_corriger", synthese="Brief solide ; l'apport original doit être plus concret.",
        besoin_satisfait="eleve", qualite_page="moyenne",
        justification_notes="Répond à la question principale avec des étapes claires. L'expérience vécue reste "
                            "trop peu visible pour une note de qualité élevée.",
        comparaison=s.Comparaison(
            ce_que_nous_apportons=["Coût par dossier signé chiffré sur un cas réel (Maître Cama)"],
            ce_qui_nous_manque=["Le top 3 détaille la fiche Google Business Profile, pas nous"],
            resume_ia="La réponse IA de Google cite des annuaires ; notre définition sourcée ferait une meilleure source."),
        grille=[s.AutoEval(question_id="q-original", reponse="partiel", justification="Un seul cas réel cité."),
                s.AutoEval(question_id="q-mieux-que-serp", reponse="oui", justification="Seul à chiffrer le coût par "
                                                                                       "dossier."),
                s.AutoEval(question_id="q-erreurs", reponse="non", justification="Aucune erreur factuelle repérée.")],
        criteres=[
            s.GoogleCheck(regle_id="utile-original", statut="a_corriger", gravite="important",
                          extrait="Être trouvé sur Google ne suffit pas", constat="L'apport reste général.",
                          correction="Citer le délai réel du premier dossier signé (question à Damien)."),
            s.GoogleCheck(regle_id="eeat-comment", statut="a_corriger", gravite="mineur", extrait="",
                          constat="Rien n'indique comment le contenu a été produit.",
                          correction="Ajouter une ligne « Rédigé avec l'aide d'une IA, relu par Damien »."),
            s.GoogleCheck(regle_id="eeat-fiabilite", statut="ok", gravite="", extrait="",
                          constat="Aucune promesse de résultat.", correction=""),
            s.GoogleCheck(regle_id="utile-longueur", statut="ok", gravite="", extrait="",
                          constat="Longueur présentée comme indicative.", correction="")]),
    s.CompetitorReport: lambda: s.CompetitorReport(
        synthese="Ourama gagne 3 places sur « référencement avocat » et publie 2 pages sur la visibilité IA.",
        faits_marquants=["Ourama passe de 6 à 3 sur « référencement avocat » (relevé DataForSEO)."],
        opportunites=[s.Opportunite(sujet="Être cité par ChatGPT quand on est avocat", concurrent="Ourama",
                                    url_concurrent="https://ourama.fr/x",
                                    pourquoi="Cité par 2 IA sur cette question, pas nous.")],
        alerte=s.AlerteConcurrent(titre="Ourama devant nous sur « référencement avocat »",
                                  pourquoi="Requête qui rapporte : il passe 3e, nous restons absents du top 10.",
                                  concurrent="Ourama")),
    s.ConversionReport: lambda: _conversion_report(),
    s.VisualReview: lambda: s.VisualReview(
        verdict="a_corriger", premier_ecran="Titre et chapô visibles, la réponse commence sous la bannière cookies.",
        encadre_visible=True, problemes=[s.VisualIssue(
            probleme="Le tableau comparatif dépasse à droite sur mobile.", gravite="important",
            correction="Dans l'Embed, entoure le tableau d'un bloc avec défilement horizontal (overflow-x:auto).")]),
    s.GoogleRecheck: lambda: s.GoogleRecheck(points=[
        s.RecheckPoint(regle_id="utile-original", corrige=True, constat="Le délai réel est maintenant cité.")]),
    s.GuidelineWatch: lambda: s.GuidelineWatch(pertinent=True, resume="Google rappelle l'importance de l'expérience "
                                               "vécue et des images originales pour ses réponses IA.", nouvelles_regles=[
        s.NewRule(regle="Privilégier des images originales (captures, schémas maison) aux images de banque.",
                  famille="Images et vidéo", source="")],
        recommandations=[
            s.AnnouncementPoint(conseil="Publier des contenus d'expérience unique plutôt que des listes génériques.",
                                traitement="deja_couvert", detail="angle-experience"),
            s.AnnouncementPoint(conseil="Utiliser des images et vidéos originales.", traitement="nouvelle_regle",
                                detail="Images originales plutôt que banque d'images."),
            s.AnnouncementPoint(conseil="Ajouter le bouton « Ajouter aux favoris » pour que les lecteurs vous "
                                        "retrouvent.", traitement="action_site", detail="Bouton sous chaque article."),
            s.AnnouncementPoint(conseil="Connecter ses comptes vidéo à la Search Console.", traitement="non_concerne",
                                detail="Pas de chaîne vidéo active pour l'instant.")],
        actions_site=[s.SiteAction(
            titre="Ajouter le bouton « Ajouter aux favoris » sous chaque article",
            pourquoi="Google : un lecteur qui ajoute le site à ses sources préférées le revoit plus souvent.",
            etapes="Ajouter le script publisher.js et le bloc google-favorites-btn sous le corps des articles du blog.",
            url=SITE + "blog/referencement-avocat", minutes=10)]), s.TechAudit: _audit, s.SchemaProposal: _schema, s.LinkPlan: _links, s.PageAddition: _addition,
    s.AltTexts: lambda: s.AltTexts(images=[s.AltText(
        src=SITE + "images/b.webp", alt="Damien Gendron en rendez-vous avec une avocate dans son cabinet",
        decorative=False)]),
}

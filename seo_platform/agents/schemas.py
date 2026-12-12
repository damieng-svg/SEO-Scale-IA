"""Formats de sortie structurés des agents."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# ---- SEO Analyst --------------------------------------------------------
Confiance = Literal["forte", "moyenne", "faible"]


class Fait(BaseModel):
    titre: str
    constat: str = Field(description="Le fait observé, chiffré, avec la période")
    famille: str = Field(description="Famille de requêtes concernée, ou « site »")
    confiance: Confiance


class Anomalie(BaseModel):
    titre: str
    constat: str
    gravite: Literal["forte", "moyenne", "faible"]
    confiance: Confiance
    verification: str = Field(description="Ce que tu as vérifié toi-même (requête GSC filtrée, page, résultats de recherche) et ce que ça montre")


class Hypothese(BaseModel):
    hypothese: str
    comment_verifier: str
    statut: Literal["nouvelle", "en_cours", "confirmee", "infirmee"]
    preuve: str = Field(description="Élément qui a fait évoluer le statut, vide si nouvelle")


class AnalystReport(BaseModel):
    resume: str = Field(description="3 phrases maximum : la tendance réelle, en séparant signal et bruit")
    indicateur_cle: str = Field(description="Visibilité sur les requêtes qui rapportent : clics, impressions, position, évolution")
    faits: list[Fait]
    anomalies: list[Anomalie]
    hypotheses: list[Hypothese]
    a_surveiller: list[str] = Field(description="Variations trop faibles pour conclure")
    visibilite_ia: str = Field(description="Résultat du test de visibilité IA si fait aujourd'hui, sinon vide")
    donnees_manquantes: list[str]


# ---- Technical SEO ------------------------------------------------------
class MetaProposal(BaseModel):
    requete_cible: str
    title: str = Field(description="Balise title, 60 caractères maximum")
    meta_description: str = Field(description="Meta description, 155 caractères maximum")
    justification: str


class MetaVariant(BaseModel):
    angle: str = Field(description="L'idée de cette version en quelques mots (ex. bénéfice, preuve, exclusivité)")
    title: str = Field(description="Balise title, 60 caractères maximum")
    meta_description: str = Field(description="Meta description, 155 caractères maximum")


class MetaChoices(BaseModel):
    requete_cible: str
    serp: str = Field(description="Ce que montrent les résultats Google actuels pour la requête : titres des "
                                  "concurrents, angle dominant, comment se démarquer")
    cannibalisation: str = Field(description="Autres pages du site sur la même requête et ce que ça implique, "
                                             "ou « aucune »")
    variantes: list[MetaVariant] = Field(description="Exactement 2 versions d'angle différent")
    recommandee: int = Field(description="Index (0 ou 1) de la version que tu recommandes")
    justification: str


class TagFix(BaseModel):
    url: str = Field(description="Adresse de la page, recopiée telle quelle")
    title: str = Field(description="Nouvelle balise title, 60 caractères maximum, unique sur le site")
    meta_description: str = Field(description="Nouvelle meta description, 155 caractères maximum, unique sur le site")
    pourquoi: str = Field(description="Une phrase pour Damien : ce qui change et pourquoi")


class TagFixes(BaseModel):
    pages: list[TagFix]


class AltText(BaseModel):
    src: str = Field(description="Adresse de l'image, recopiée telle quelle")
    alt: str = Field(description="Texte alternatif en français, une phrase de 5 à 15 mots qui décrit l'image utile "
                                 "à la page ; vide si l'image est purement décorative")
    decorative: bool = Field(description="True si l'image n'apporte rien au contenu (fond, motif, séparateur)")


class AltTexts(BaseModel):
    images: list[AltText]


class SchemaProposal(BaseModel):
    types: list[str] = Field(description="Types schema.org utilisés, ex. ProfessionalService, WebSite, BlogPosting")
    jsonld: str = Field(description="Le JSON-LD complet (objet JSON, éventuellement avec @graph), sans balise <script>")
    explication: str = Field(description="En deux phrases pour Damien : ce que ce balisage apporte à cette page")
    a_verifier: list[str] = Field(description="Informations à confirmer par Damien (dates, adresse, prix…)")


class LinkSuggestion(BaseModel):
    page_source: str = Field(description="URL de l'article où ajouter le lien")
    phrase_existante: str = Field(description="Phrase copiée mot pour mot de l'article, à remplacer")
    nouvelle_phrase: str = Field(description="La même phrase réécrite avec le lien (le moins de changements possible)")
    ancre: str = Field(description="Texte exact du lien, présent dans la nouvelle phrase")
    pourquoi: str


class LinkPlan(BaseModel):
    suggestions: list[LinkSuggestion]
    resume: str = Field(description="En une phrase pour Damien : ce que ces liens apportent")


class PageAddition(BaseModel):
    apres: str = Field(description="Phrase existante de la page, copiée mot pour mot : le bloc est inséré juste après son paragraphe")
    titre: str = Field(description="Intertitre H2 de la section ajoutée (vide pour un simple bloc de réservation)")
    paragraphes: list[str] = Field(description="Paragraphes ajoutés (vide pour un simple bloc de réservation)")
    accroche: str = Field(description="Phrase qui amène la prise de rendez-vous (vide si aucune)")
    bouton: str = Field(description="Texte du bouton de réservation (vide si pas de bouton)")
    pourquoi: str = Field(description="En une phrase pour Damien : pourquoi ici et ce que ça apporte")


class TechIssue(BaseModel):
    url: str
    probleme: str
    gravite: Literal["critique", "important", "mineur"]
    correction: str


class TechAudit(BaseModel):
    resume: str
    problemes: list[TechIssue]


# ---- Content Strategist -------------------------------------------------
class ContentIdea(BaseModel):
    type: Literal["nouvel_article", "mise_a_jour"]
    titre: str
    url_existante: str = Field(description="URL à mettre à jour, vide pour un nouvel article")
    mot_cle_principal: str
    mots_cles_secondaires: list[str]
    intention: str = Field(description="Intention de recherche de l'avocat qui tape la requête")
    angle: str
    plan: list[str] = Field(description="Intertitres H2/H3 proposés")
    maillage_interne: list[str] = Field(description="URLs internes à lier")
    justification: str = Field(description="Pourquoi maintenant, avec les données GSC")
    priorite: Literal["haute", "moyenne", "basse"]


class LienSortant(BaseModel):
    url: str
    ancre: str


class Media(BaseModel):
    type: Literal["image", "schema", "capture", "video"]
    description: str = Field(description="Ce que montre le visuel et pourquoi il aide le lecteur")
    alt: str = Field(description="Texte alternatif descriptif (pas une liste de mots-clés)")
    emplacement: str = Field(description="Sous quel intertitre, près du texte qu'il illustre")


class ContentBrief(BaseModel):
    """Brief v2 : bâti après enquête (Google, pages concurrentes, nos pages, volumes)."""
    type: Literal["nouvel_article", "mise_a_jour", "page_matiere"]
    titre: str
    url_existante: str = Field(description="URL à mettre à jour, vide pour un nouveau contenu")
    mot_cle_principal: str
    volume_mensuel: int = Field(description="Volume Google France (DataForSEO) ; -1 si inconnu")
    mots_cles_secondaires: list[str]
    intention: str = Field(description="Ce que cherche l'avocat qui tape la requête")
    etape: Literal["decouverte", "comparaison", "decision"] = Field(
        description="Où en est le lecteur : découvre le sujet, compare des solutions, prêt à choisir une agence")
    serp: str = Field(description="Ce que montre Google aujourd'hui : types de pages, formats, longueur, sous-sujets "
                                  "communs, questions posées, réponse IA présente ou non")
    angle: str = Field(description="Ce qui nous différencie de ce qui est déjà classé")
    plan: list[str] = Field(description="Intertitres H2/H3 dans l'ordre")
    longueur_cible: int = Field(description="Nombre de mots visé, justifié par la SERP")
    sous_sujets_obligatoires: list[str]
    questions_ia: list[str] = Field(description="Questions posées aux IA où nous sommes absents, à couvrir")
    passages_citables: list[str] = Field(description="Définitions, chiffres sourcés, listes que les IA peuvent reprendre")
    preuves: list[str] = Field(description="Preuves à intégrer : étude de cas, résultats, expérience de Damien")
    cta: str = Field(description="Quel appel à l'action et où le placer")
    liens_sortants: list[LienSortant] = Field(description="Liens à faire depuis ce contenu, dont une page qui vend")
    liens_entrants: list[str] = Field(description="Pages existantes qui devront pointer vers ce contenu")
    title: str = Field(description="Balise title proposée, 60 caractères max")
    meta_description: str = Field(description="155 caractères max")
    vigilance_deontologie: list[str] = Field(description="Points de déontologie à anticiper pour ce sujet")
    justification: str = Field(description="Pourquoi ce contenu maintenant : données et enjeu business")
    critere_succes_j28: str
    priorite: Literal["haute", "moyenne", "basse"]
    en_bref: str = Field(description="Décision en 30 secondes, 3 phrases max : ce qu'on fait, pourquoi maintenant "
                                     "(chiffre à l'appui), ce que ça peut rapporter en rendez-vous")
    questions_pour_damien: list[str] = Field(
        description="2 ou 3 questions que seul Damien peut trancher et qui rendront le contenu unique : anecdote "
                    "réelle, chiffre d'un client, avis tranché, cas vécu. Pas de questions dont la réponse est en ligne")
    a_garder: list[str] = Field(description="Mise à jour seulement : sections et requêtes qui marchent déjà, à ne pas "
                                            "toucher (vide pour un nouveau contenu)")
    a_ajouter: list[str] = Field(description="Mise à jour seulement : ce qui manque par rapport à Google et aux IA")
    a_retirer: list[str] = Field(description="Mise à jour seulement : passages datés, faux, hors sujet ou qui diluent")
    h1: str = Field(description="Titre principal visible (H1), clair, cohérent avec le title sans le copier mot pour mot")
    apport_original: list[str] = Field(
        description="Ce que ce contenu apporte et qu'aucune page classée n'a : expérience vécue, donnée propre, "
                    "méthode, avis d'expert (règle Google « non-commodity »)")
    format_editorial: Literal["essai", "retour_experience", "test", "etude_de_cas", "donnees_propres",
                              "methode_appliquee"] = Field(
        default="retour_experience",
        description="Format qui rend le contenu impossible à copier (règle Google « angle-experience ») : essai "
                    "argumenté avec avis tranché, retour d'expérience, test mené par SEO Scale, étude de cas, données "
                    "propres, méthode maison appliquée à un cas. Jamais un « top 10 » ou un article définition")
    preuve_unique: str = Field(
        default="",
        description="La preuve vécue sur laquelle tout l'article repose, en une ou deux phrases (ce que SEO Scale "
                    "a fait, vu, mesuré ou raté) et où elle apparaît (dès le chapô ou la première section)")
    auteur: str = Field(description="Qui signe (nom, rôle) et ce qui le rend crédible sur ce sujet, pour la signature "
                                    "et la bio ; jamais un profil inventé")
    sources: list[str] = Field(description="Sources officielles à citer pour les faits (RIN, CNB, Google, décret…)")
    medias: list[Media] = Field(description="Visuels utiles (au moins un), avec texte alternatif et emplacement")
    changements_significatifs: list[str] = Field(
        description="Mise à jour seulement : ce qui change vraiment et justifie une nouvelle date ; vide sinon")
    mention_ia: str = Field(description="Phrase courte de transparence sur l'aide de l'IA si un lecteur peut se poser "
                                        "la question, sinon vide")


class ContentPlan(BaseModel):
    synthese: str
    idees: list[ContentIdea]


# ---- Content Writer -----------------------------------------------------
class FaqItem(BaseModel):
    question: str
    reponse: str


class Changement(BaseModel):
    type: Literal["garde", "ajoute", "reecrit", "retire"]
    section: str
    detail: str = Field(description="Ce qui change et pourquoi, en une phrase")


class ArticleDraft(BaseModel):
    titre_h1: str
    slug: str
    meta_title: str
    meta_description: str
    chapo: str = Field(description="Résumé de 2 phrases affiché en tête et dans la liste du blog")
    corps_html: str = Field(description="Corps de l'article en HTML (h2, h3, p, ul, ol, li, table, thead, tbody, "
                                        "tr, th, td, strong, em, a). Sous chaque h2 : d'abord la réponse en 40 à 60 mots")
    faq: list[FaqItem]
    sources: list[str] = Field(description="Textes ou sources officielles cités (RIN, décrets, CNB...)")
    questions_cles: list[str] = Field(
        description="2 questions, formulées comme un avocat les poserait à ChatGPT ou Google, auxquelles cet article "
                    "répond le mieux ; elles rejoindront le panel IA hebdomadaire pour mesurer si l'article est cité")
    points_a_verifier: list[str] = Field(description="Affirmations que Damien doit vérifier avant publication")
    signature_auteur: str = Field(description="Signature et bio courte de l'auteur, exactes (celles du brief)")
    images: list[Media] = Field(description="Visuels à produire et à placer, avec texte alternatif")
    changements: list[Changement] = Field(
        description="Mise à jour seulement : section par section, ce qui est gardé, ajouté, réécrit ou retiré "
                    "par rapport au texte actuel ; vide pour un nouvel article")


class DiagElement(BaseModel):
    libelle: str = Field(description="Court : 2 à 6 mots")
    detail: str = Field(description="Une phrase courte, ou la valeur de la 1re colonne pour une comparaison")
    valeur: str = Field(description="Chiffre (type chiffres), valeur de la 2e colonne (comparaison), sinon vide")


class DiagramSpec(BaseModel):
    image_index: int = Field(description="Position du visuel dans la liste images de l'article (0 = premier)")
    titre: str
    type: Literal["etapes", "comparaison", "chiffres", "liste"]
    colonnes: list[str] = Field(description="Comparaison : les 2 intitulés de colonnes ; sinon vide")
    elements: list[DiagElement] = Field(description="3 à 8 éléments")
    source: str = Field(description="Source des chiffres (étude de cas, Damien, texte officiel), sinon vide")


class DiagramSet(BaseModel):
    schemas: list[DiagramSpec]


class Remplacement(BaseModel):
    avant: str = Field(description="Passage EXACT copié du texte actuel (corps HTML, chapô ou réponse de FAQ)")
    apres: str = Field(description="Passage corrigé")
    raison: str


class Corrections(BaseModel):
    remplacements: list[Remplacement]
    meta_title: str = Field(description="Nouveau meta title si à corriger, sinon vide")
    meta_description: str = Field(description="Nouvelle meta description si à corriger, sinon vide")


# ---- Relecteur Google -----------------------------------------------------
class GoogleCheck(BaseModel):
    regle_id: str
    statut: Literal["ok", "a_corriger", "non_applicable"]
    gravite: Literal["bloquant", "important", "mineur", ""] = Field(
        description="Si à corriger : bloquant (Google pénaliserait ou le lecteur serait trompé), important (la page "
                    "perd nettement en qualité), mineur (finition) ; vide sinon")
    extrait: str = Field(description="Si à corriger : passage EXACT copié du contenu (ou nom du champ du brief) ; "
                                     "vide sinon")
    constat: str = Field(description="Ce que tu observes dans le contenu, en une phrase")
    correction: str = Field(description="Correction précise si à corriger, sinon vide")


class AutoEval(BaseModel):
    question_id: str
    reponse: Literal["oui", "partiel", "non", "non_applicable"]
    justification: str = Field(description="Une phrase, avec un élément précis du contenu")


class Comparaison(BaseModel):
    ce_que_nous_apportons: list[str] = Field(description="Ce que notre contenu dit et que les pages classées ne "
                                                         "disent pas (précis)")
    ce_qui_nous_manque: list[str] = Field(description="Ce que les pages classées ou la réponse IA de Google couvrent "
                                                      "et que nous ne couvrons pas")
    resume_ia: str = Field(description="Ce que dit la réponse IA de Google et si notre contenu ferait une meilleure "
                                       "source ; « pas de réponse IA » sinon")


class GoogleReview(BaseModel):
    verdict: Literal["conforme", "a_corriger"]
    synthese: str
    besoin_satisfait: Literal["echec", "faible", "moyen", "eleve", "total"] = Field(
        description="Note « Needs Met » des évaluateurs Google pour la requête principale")
    qualite_page: Literal["tres_faible", "faible", "moyenne", "elevee", "tres_elevee"] = Field(
        description="Note « Page Quality » des évaluateurs Google (E-E-A-T, soin, fiabilité)")
    justification_notes: str = Field(description="Pourquoi ces deux notes, en 2 phrases")
    comparaison: Comparaison
    grille: list[AutoEval] = Field(description="Une réponse par question de la grille officielle de Google")
    criteres: list[GoogleCheck]


class RecheckPoint(BaseModel):
    regle_id: str
    corrige: bool
    constat: str


class GoogleRecheck(BaseModel):
    points: list[RecheckPoint]


class Desaccord(BaseModel):
    sujet: str
    premier_relecteur: str
    second_avis: str
    extrait: str = ""


class Oubli(BaseModel):
    probleme: str
    extrait: str = ""
    gravite: Literal["bloquant", "important", "mineur"] = "important"


class SecondOpinion(BaseModel):
    accord_global: bool
    besoin_satisfait: Literal["echec", "faible", "moyen", "eleve", "total"]
    qualite_page: Literal["tres_faible", "faible", "moyenne", "elevee", "tres_elevee"]
    synthese: str
    desaccords: list[Desaccord] = []
    oublis: list[Oubli] = []


class VisualIssue(BaseModel):
    probleme: str = Field(description="Ce que tu vois, précisément (où sur la page)")
    gravite: Literal["bloquant", "important", "mineur"]
    correction: str = Field(description="Ce que Damien doit changer dans Webflow")


class VisualReview(BaseModel):
    verdict: Literal["ok", "a_corriger"]
    premier_ecran: str = Field(description="Ce qu'on voit sans défiler, en une phrase")
    encadre_visible: bool = Field(description="L'encadré « Réserver mon analyse offerte » est visible et lisible")
    problemes: list[VisualIssue]


class NewRule(BaseModel):
    regle: str = Field(description="Règle concrète et vérifiable sur un contenu, en une phrase")
    famille: str
    source: str = Field(description="URL de l'annonce Google")


class AnnouncementPoint(BaseModel):
    conseil: str = Field(description="Un conseil ou changement de l'annonce, en une phrase fidèle")
    traitement: Literal["deja_couvert", "nouvelle_regle", "action_site", "non_concerne"]
    detail: str = Field(description="Id de la règle qui le couvre, règle ajoutée, action proposée, ou pourquoi "
                                    "seo-avocat.fr n'est pas concerné")


class SiteAction(BaseModel):
    titre: str = Field(description="Action concrète, verbe d'abord (ex. Ajouter le bouton « Ajouter aux favoris »)")
    pourquoi: str = Field(description="Ce que dit Google et ce que ça peut rapporter à seo-avocat.fr")
    etapes: str = Field(description="Étapes précises pour seo-avocat.fr (pages, réglages, où cliquer)")
    url: str = Field(description="Page du site concernée, vide si c'est un réglage de compte")
    minutes: int = Field(description="Temps estimé pour Damien s'il le fait lui-même")


class GuidelineWatch(BaseModel):
    pertinent: bool = Field(description="Vrai si l'annonce change la façon de produire nos contenus ou demande "
                                        "une action sur le site ou un compte")
    resume: str
    recommandations: list[AnnouncementPoint] = Field(
        default_factory=list, description="TOUS les conseils de l'annonce, un par un, dans l'ordre")
    nouvelles_regles: list[NewRule]
    actions_site: list[SiteAction] = Field(default_factory=list)


# ---- Legal Reviewer -----------------------------------------------------
class ComplianceIssue(BaseModel):
    extrait: str
    regle: str
    explication: str
    correction_proposee: str
    remplacement: str = Field(description="Texte exact qui remplace l'extrait, prêt à publier ; vide si le "
                                          "problème ne se règle pas en remplaçant ce passage")
    gravite: Literal["bloquant", "a_corriger", "suggestion"]


class Replacement(BaseModel):
    avant: str = Field(description="Passage exact à remplacer, copié mot pour mot du contenu")
    apres: str = Field(description="Version corrigée de ce passage, prête à publier")


class LegalFixes(BaseModel):
    corrections: list[Replacement]


class ComplianceReport(BaseModel):
    verdict: Literal["conforme", "a_corriger", "bloquant"]
    synthese: str
    problemes: list[ComplianceIssue]


# ---- SEO Director -------------------------------------------------------
class Priority(BaseModel):
    titre: str
    pourquoi: str


class DirectorBrief(BaseModel):
    titre_du_jour: str
    resume: str = Field(description="Ce qui a été fait, ce qui a évolué, en 4 à 6 phrases")
    alertes: list[str]
    priorites: list[Priority]
    decisions_attendues: list[str] = Field(description="Ce que Damien doit trancher aujourd'hui")


class Opportunite(BaseModel):
    sujet: str = Field(description="Sujet ou requête à travailler")
    concurrent: str
    url_concurrent: str = Field(description="Leur page qui se classe ou est citée, sinon vide")
    pourquoi: str = Field(description="Le fait qui le justifie (position, citation IA, nouvelle page)")


class AlerteConcurrent(BaseModel):
    titre: str
    pourquoi: str = Field(description="Le fait précis et ce qu'il menace (rendez-vous, requête qui rapporte, offre)")
    concurrent: str


class CompetitorReport(BaseModel):
    synthese: str = Field(description="3 phrases max : ce qui a bougé cette semaine chez les concurrents")
    faits_marquants: list[str] = Field(description="Faits datés et chiffrés, 5 au plus")
    opportunites: list[Opportunite] = Field(description="3 au plus, pour le Content Strategist")
    alerte: AlerteConcurrent | None = Field(
        description="Seulement si un fait menace vraiment les rendez-vous (concurrent qui passe devant sur une "
                    "requête qui rapporte, offre qui attaque la nôtre) ; sinon null")


class AuthorityTarget(BaseModel):
    domaine: str
    url: str = Field(description="Page précise (article, émission, rubrique tribune, page partenaires)")
    nom: str
    type: Literal["media_juridique", "ordre_incubateur", "podcast", "annuaire_qualite", "partenaire",
                  "mention_sans_lien", "autre"]
    pourquoi: str = Field(description="Le fait mesuré qui en fait une cible (cité par les IA sur telle question, "
                                      "top 10 de telle requête, a déjà invité un concurrent…)")
    angle: str = Field(description="Ce que Damien propose, appuyé sur un chiffre ou un cas réel de SEO Scale")
    objet: str
    message: str = Field(description="Message court et personnalisé, prêt à envoyer par Damien (pas commercial)")
    contact: str = Field(description="Où trouver le contact (page contact, formulaire, profil) ; jamais d'adresse "
                                     "e-mail inventée")
    minutes: int = Field(description="Temps pour Damien, 20 max")
    pertinence: int = Field(description="1 à 5 : lu par des avocats ou cité par les IA sur nos sujets")
    autorite: int = Field(description="1 à 5 : site reconnu, éditorial, cité ailleurs")
    probabilite: int = Field(description="1 à 5 : chance réaliste d'obtenir la mention")


class BrandProfile(BaseModel):
    plateforme: str
    url: str
    etat: Literal["ok", "a_creer", "incoherent"]
    action: str = Field(description="Ce qu'il faut faire, vide si ok")


class LinkableAsset(BaseModel):
    titre: str
    pourquoi: str
    donnees: str = Field(description="Données réelles de SEO Scale à utiliser (panel IA, cas clients anonymisés…)")


class AuthorityPlan(BaseModel):
    synthese: str
    cibles: list[AuthorityTarget] = Field(description="3 au plus, les meilleures, dont les mentions sans lien")
    profils_marque: list[BrandProfile] = Field(description="Présence et cohérence de SEO Scale / Damien Gendron "
                                                           "sur les profils qui comptent pour Google et les IA")
    contenu_aimant: LinkableAsset | None = Field(description="Une idée de contenu qui attire des liens (une fois "
                                                             "par mois, sinon null)")


# ---- Conversion ---------------------------------------------------------
class PageCheck(BaseModel):
    point: Literal["promesse_premier_ecran", "preuves", "bouton_visible", "objections", "mots_des_requetes",
                   "mobile", "comportement_clarity", "parcours_apres_clic"]
    etat: Literal["ok", "faible", "absent"]
    constat: str = Field(description="Ce que tu vois précisément (texte cité, capture, chiffre Clarity ou GA4)")


class PageDiagnosis(BaseModel):
    url: str
    resume: str = Field(description="Une phrase : pourquoi cette page convertit ou pas")
    controles: list[PageCheck]


class ConversionTest(BaseModel):
    url: str = Field(description="Page à modifier, parmi les pages diagnostiquées")
    titre: str = Field(description="Ce qu'on change, en 8 mots")
    emplacement: str = Field(description="Où exactement dans Webflow (section, bloc, élément)")
    texte_actuel: str = Field(description="Texte exact actuellement sur la page (copié de la page), vide si ajout")
    texte_nouveau: str = Field(description="Texte exact à mettre, prêt à coller")
    hypothese: str = Field(description="Pourquoi cela devrait aider, appuyé sur un fait mesuré (fuite, Clarity, "
                                       "objection d'appel, requêtes de la page)")
    indicateur: Literal["clic_reserver", "rendez_vous", "defilement", "clics_rage", "retours_rapides"]
    effet_attendu: str = Field(description="Effet réaliste et chiffré, ex. « +20 % de clics Réserver »")
    minutes: int = Field(description="Temps pour Damien dans Webflow, 30 max")
    impact: int = Field(description="1 à 5 : effet probable sur les rendez-vous")
    confiance: int = Field(description="1 à 5 : solidité des preuves")


class ConversionReport(BaseModel):
    synthese: str = Field(description="3 phrases max : où se perdent les cabinets et quoi faire en premier")
    diagnostics: list[PageDiagnosis]
    apres_clic: list[str] = Field(description="Constats sur le formulaire cal.com, les rendez-vous non honorés et "
                                              "le suivi (3 au plus)")
    reponses_objections: list[str] = Field(description="Pour chaque objection fréquente des appels : où et comment "
                                                       "y répondre sur le site (3 au plus)")
    tests: list[ConversionTest] = Field(description="2 au plus, les plus rentables ; aucun sur une page déjà en test")
    sessions_a_regarder: list[str] = Field(description="1 ou 2 filtres d'enregistrements Clarity à regarder et "
                                                       "pourquoi (vide sans Clarity)")

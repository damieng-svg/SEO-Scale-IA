"""Règles de Google sur le contenu, traduites en exigences pour nos briefs et nos articles.

Chaque règle cite sa source officielle (Google Search Central). Elle est appliquée de trois façons :
- « code » : vérifiée automatiquement, sans IA, avant que la proposition arrive à Damien ;
- « revue » : jugée par le Relecteur Google (une IA), qui dit ok / à corriger règle par règle ;
- « consigne » : rappelée aux agents dans leur prompt (pas vérifiable sur un brief).
Les règles ajoutées après une mise à jour de Google (veille hebdomadaire validée par Damien) s'ajoutent à la liste.
"""
from __future__ import annotations

import json
import re
import unicodedata

H = "https://developers.google.com/search/docs/fundamentals/creating-helpful-content?hl=fr"
AI = "https://developers.google.com/search/docs/fundamentals/ai-optimization-guide"
SPAM = "https://developers.google.com/search/docs/essentials/spam-policies"
TITLE = "https://developers.google.com/search/docs/appearance/title-link"
SNIPPET = "https://developers.google.com/search/docs/appearance/snippet"
GUIDE26 = "https://services.google.com/fh/files/misc/2026_seo_in_ai_search_guide_for_marketers.pdf"
CONV = "https://developers.google.com/search/blog/2026/12/the-ai-search-conversation"
LINKS = "https://developers.google.com/search/docs/crawling-indexing/links-crawlable"
IMAGES = "https://developers.google.com/search/docs/appearance/google-images"
FAV = "https://developers.google.com/search/docs/appearance/favorites"

EXTRA_KEY = "google_rules_extra"

# (id, famille, règle, application, source)
RULES: list[tuple[str, str, str, str, str]] = [
    ("utile-original", "Contenu utile", "Apporter une information, une analyse ou une expérience que les pages déjà "
     "classées n'ont pas (contenu « non-commodity »), pas reformuler ce qui existe.", "code+revue", H),
    ("utile-complet", "Contenu utile", "Traiter le sujet en entier : le lecteur n'a pas besoin de refaire une "
     "recherche pour trouver mieux ailleurs. Couvrir aussi les questions longues et les questions de suite.",
     "revue", GUIDE26),
    ("utile-pas-resume", "Contenu utile", "Ne pas se contenter de résumer d'autres sources : citer ne remplace pas un "
     "travail original.", "revue", H),
    ("utile-audience", "Contenu utile", "Écrire pour l'audience du site (avocats qui veulent des dossiers), pas sur un "
     "sujet tendance hors de notre expertise.", "revue", H),
    ("utile-longueur", "Contenu utile", "Aucune longueur idéale : la longueur sert le sujet, jamais un objectif de mots "
     "(Google le cite comme signe de contenu fait pour les moteurs).", "consigne+revue", AI),
    ("utile-non-confirme", "Contenu utile", "Ne pas répondre à une question qui n'a pas de réponse confirmée "
     "(chiffre, délai ou résultat que personne ne peut garantir).", "revue", H),
    ("utile-satisfaisant", "Contenu utile", "Le lecteur doit repartir aidé et satisfait ; la page mérite d'être "
     "gardée en favori, partagée ou recommandée.", "revue", H),
    ("eeat-qui", "Qui, comment, pourquoi", "Qui : auteur identifié (signature) avec une bio exacte qui montre son "
     "expérience ; jamais de faux profil, de photo générée ou de qualification inventée.", "code+revue", H),
    ("eeat-experience", "Qui, comment, pourquoi", "Montrer l'expérience vécue : cas réels, chiffres réels (avec "
     "accord du client), avis tranché de quelqu'un qui pratique.", "revue", CONV),
    ("eeat-sources", "Qui, comment, pourquoi", "Sourcer les faits (textes officiels, CNB, Google) et ne laisser "
     "aucune erreur factuelle facile à vérifier.", "code+revue", H),
    ("eeat-fiabilite", "Qui, comment, pourquoi", "La fiabilité prime : exactitude, honnêteté, pas de promesse de "
     "résultat. Rien qu'un avocat lecteur pourrait prendre en défaut.", "revue", H),
    ("eeat-comment", "Qui, comment, pourquoi", "Comment : si un lecteur peut se demander comment le contenu a été "
     "produit, dire simplement que l'IA a aidé et qu'un humain a vérifié.", "revue", H),
    ("eeat-pourquoi", "Qui, comment, pourquoi", "Pourquoi : le contenu existe d'abord pour aider le lecteur, pas pour "
     "attirer du trafic de moteur.", "revue", H),
    ("titre-descriptif", "Title et H1", "Title unique, descriptif et concis, l'information importante en premier, "
     "différent des autres pages du site (pas de gabarit).", "code", TITLE),
    ("titre-bourrage", "Title et H1", "Pas de mot répété ni de bourrage de mots-clés dans le title.", "code", TITLE),
    ("titre-exageration", "Title et H1", "Titre sans exagération ni effet choc (« meilleur », « n°1 », "
     "« incroyable », « garanti »…).", "code+revue", H),
    ("titre-h1", "Title et H1", "Un H1 clair, le plus visible de la page, cohérent avec le title (Google réécrit le "
     "title s'il ne correspond pas à la page).", "code", TITLE),
    ("meta-unique", "Meta description", "Meta description unique par page qui résume la page de façon "
     "convaincante.", "code", SNIPPET),
    ("structure-lisible", "Structure", "Paragraphes courts et intertitres clairs, rédigés pour des humains.",
     "code+revue", AI),
    ("structure-mots", "Structure", "Employer naturellement les mots que tapent les lecteurs (Search Console) ; pas de "
     "formulations spéciales pour l'IA ni de chasse aux variantes de longue traîne.", "revue", AI),
    ("medias", "Images et vidéo", "Images (ou vidéo) de qualité, utiles, près du texte qu'elles illustrent, avec un "
     "texte alternatif descriptif et un nom de fichier parlant.", "code", IMAGES),
    ("liens-ancres", "Liens", "Liens en <a href> avec des ancres descriptives (jamais « cliquez ici »).", "code", LINKS),
    ("liens-naturels", "Liens", "Aucun lien acheté, échangé ou placé pour manipuler le classement.", "consigne", SPAM),
    ("spam-porte", "Anti-spam", "Pas de pages « porte d'entrée » : chaque page par matière doit être vraiment "
     "différente, pas un gabarit où seule la matière change.", "code", SPAM),
    ("spam-masse", "Anti-spam", "Pas de production en masse : chaque contenu a une justification et une relecture "
     "humaine (Damien valide chaque brief et chaque article).", "consigne", SPAM),
    ("spam-bourrage", "Anti-spam", "Pas de bourrage de mots-clés dans le texte (mot-clé répété hors de propos).",
     "code", SPAM),
    ("spam-ia-manipulation", "Anti-spam", "Ne rien faire pour manipuler les réponses de l'IA de Google (mentions "
     "inauthentiques, pages créées pour les variantes de requêtes).", "consigne", SPAM),
    ("ia-pas-de-special", "Réponses IA de Google", "Pas de llms.txt, de balisage « spécial IA » ni de découpage "
     "artificiel : optimiser pour l'IA de Google, c'est du SEO.", "consigne", AI),
    ("ia-balisage-visible", "Réponses IA de Google", "Données structurées : uniquement ce qui est visible sur la page, "
     "validées ; pas indispensables pour l'IA.", "consigne", GUIDE26),
    ("fraicheur-dates", "Fraîcheur", "Ne changer la date d'une page qu'après une modification significative ; "
     "mettre à jour ce qui est daté, retirer ce qui ne sert plus.", "code", H),
    ("reponse-directe", "Écriture pour la recherche et l'IA", "Répondre clairement et tôt : sous chaque intertitre, "
     "la réponse en 40 à 60 mots, puis le détail ; chapô de 3 phrases au plus.", "code", GUIDE26),
    ("passage-autonome", "Écriture pour la recherche et l'IA", "Chaque section se comprend seule (sujet nommé, pas de "
     "« comme vu plus haut »), sans découper artificiellement le texte.", "code", AI),
    ("format-intention", "Écriture pour la recherche et l'IA", "Le format suit l'intention : tableau pour comparer, "
     "liste numérotée pour des étapes, définition en une phrase.", "code", GUIDE26),
    ("passage-source", "Écriture pour la recherche et l'IA", "Chaque chiffre a sa source (et sa date) dans la même "
     "phrase.", "code", H),
    ("passage-entites", "Écriture pour la recherche et l'IA", "Nommer les acteurs, lieux et notions (SEO Scale, la "
     "matière, la ville) plutôt que des pronoms vagues.", "code", GUIDE26),
    ("passage-citable", "Écriture pour la recherche et l'IA", "Couvrir les passages citables et les questions IA du "
     "brief, chacune avec une section ou une FAQ dédiée.", "code", CONV),
    # Billet Google du 1er décembre 2026 « How to be heard within the AI search conversation » : 5 conseils.
    ("angle-experience", "Être entendu dans la recherche IA", "Bâtir chaque contenu sur une expertise ou une "
     "expérience que nous seuls avons : essai argumenté (avis tranché), retour d'expérience, test mené par SEO Scale, "
     "étude de cas, données propres, méthode maison appliquée. Pas d'article « base de connaissance » générique "
     "(« top 10 », « X conseils pour », « qu'est-ce que », « guide complet ») qui redit ce que tout le monde sait.",
     "code+revue", CONV),
    ("angle-preuve-vecue", "Être entendu dans la recherche IA", "Le cœur de l'article est la preuve vécue (ce qu'on a "
     "fait, vu, mesuré, raté) et elle arrive tôt, pas en encadré final ; le savoir général ne sert qu'à la "
     "replacer dans son contexte.", "code+revue", CONV),
    ("lacunes-requetes-ia", "Être entendu dans la recherche IA", "Choisir les sujets à partir des requêtes IA et de "
     "la part d'impressions de la Search Console : couvrir les questions où nous sommes absents plutôt qu'un sujet "
     "saturé où nous n'apportons rien.", "consigne", CONV),
    ("multimodal", "Être entendu dans la recherche IA", "Recherche multimodale (voix, image, document) : visuels "
     "originaux (captures réelles anonymisées, schémas maison, photo de l'auteur), vidéo courte quand elle explique "
     "mieux ; jamais d'image de banque ni d'illustration décorative.", "revue", CONV),
    ("plateformes-video-social", "Être entendu dans la recherche IA", "Même expertise, même nom et lien vers le site "
     "sur les plateformes où les avocats s'informent (LinkedIn, YouTube) ; rattacher ces comptes à la Search "
     "Console quand Google le permet.", "consigne", CONV),
    ("participation-authentique", "Être entendu dans la recherche IA", "Participer aux forums, commentaires et avis "
     "sous son vrai nom, en respectant les règles de chaque communauté ; aucune mention ou éloge payé non déclaré, "
     "aucun avis obtenu contre contrepartie.", "consigne", CONV),
    ("favoris-google", "Être entendu dans la recherche IA", "Aider le lecteur à nous retrouver : bouton Google "
     "« Ajouter aux favoris » (sources préférées) sur chaque article, et le proposer dans la conclusion quand le "
     "lecteur a été aidé.", "consigne", FAV),
    ("mesure-business", "Mesure", "Mesurer des résultats business (rendez-vous), pas seulement des clics.", "code", GUIDE26),
]

EXAGGERATION = ["meilleur", "meilleure", "n°1", "no 1", "numero 1", "numéro 1", "incroyable", "garanti", "garantie",
                "100 %", "100%", "secret", "choc", "jamais vu", "ultime", "révolutionnaire", "imbattable", "leader"]
GENERIC_FORMATS = [r"\btop ?\d+\b", r"^\s*\d+\s+(conseils|astuces|erreurs|choses|etapes|raisons|"
                   r"outils|questions|points|regles|cles|facons|manieres|methodes)\b",
                   r"\bqu.est.ce qu", r"\bdefinition\b", r"\btout savoir\b", r"\bguide (complet|ultime|definitif)\b",
                   r"\bce qu.il faut savoir\b", r"\bles bases\b"]
UNIQUE_FORMATS = ("essai", "retour_experience", "test", "etude_de_cas", "donnees_propres", "methode_appliquee")
GENERIC_ANCHORS = {"ici", "cliquez ici", "en savoir plus", "lire la suite", "ce lien", "lien", "voir", "plus"}
STOPWORDS = set("le la les de des du un une et ou a à au aux en pour par sur dans avec son sa ses vos votre nos notre "
                "est qui que quoi comment pourquoi l d qu ce cette ces : - | –".split())


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", (s or "").lower()).encode("ascii", "ignore").decode()


def words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _ascii(s)) if w not in STOPWORDS and len(w) > 1]


def all_rules(db) -> list[dict]:
    base = [{"id": i, "famille": f, "regle": r, "application": a, "source": s} for i, f, r, a, s in RULES]
    extra = json.loads(db.get_kv(EXTRA_KEY) or "[]")
    return base + [r | {"application": r.get("application", "revue"), "ajoutee_le": r.get("ajoutee_le")} for r in extra]


def for_prompt(db) -> str:
    """Bloc ajouté aux consignes du Content Strategist, du Content Writer et du Relecteur Google."""
    lines = ["## Règles de Google sur le contenu (à respecter toutes ; l'id sert au contrôle)"]
    fam = None
    for r in all_rules(db):
        if r["famille"] != fam:
            fam = r["famille"]
            lines.append(f"\n### {fam}")
        lines.append(f"- [{r['id']}] {r['regle']}")
    return "\n".join(lines)


def generic_format(text: str) -> list[str]:
    """Formules d'article « base de connaissance » (top 10, X conseils, qu'est-ce que…) dans un title ou un H1."""
    t = _ascii(text)
    return [m.group(0).strip() for pat in GENERIC_FORMATS for m in [re.search(pat, t)] if m]


def exaggerations(text: str) -> list[str]:
    t = " " + _ascii(text) + " "
    return [w for w in EXAGGERATION if re.search(r"(?<![a-z])" + re.escape(_ascii(w)) + r"(?![a-z])", t)]


def repeated_words(title: str) -> list[str]:
    ws = words(title)
    return sorted({w for w in ws if ws.count(w) >= 2 and len(w) > 3})


def similarity(a: list[str], b: list[str]) -> float:
    sa, sb = set(words(" ".join(a))), set(words(" ".join(b)))
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def keyword_density(text_html: str, keyword: str) -> float:
    text = re.sub(r"<[^>]+>", " ", text_html or "")
    total = len(re.findall(r"\w+", text))
    kw = _ascii(keyword).strip()
    if not total or not kw:
        return 0.0
    n = len(re.findall(r"(?<![a-z])" + re.escape(kw) + r"(?![a-z])", _ascii(text)))
    return n * len(kw.split()) / total


# Questions d'auto-évaluation publiées par Google (texte officiel, page « Créer du contenu utile », en français).
GRILLE: list[tuple[str, str, str]] = [
    ("q-original", "Contenu et qualité", "Votre contenu fournit-il des informations, des rapports ou des travaux de "
     "recherche ou d'analyse véritablement originaux ?"),
    ("q-exhaustif", "Contenu et qualité", "Offre-t-il une description substantielle ou exhaustive du sujet ?"),
    ("q-utile", "Contenu et qualité", "Fournit-il des informations réellement utiles et intéressantes ?"),
    ("q-valeur-ajoutee", "Contenu et qualité", "Si votre contenu s'appuie sur d'autres sources, l'avez-vous simplement "
     "recopié ou reformulé, ou y avez-vous apporté de la valeur ajoutée et une touche d'originalité ?"),
    ("q-titre-resume", "Contenu et qualité", "Le titre résume-t-il clairement le contenu de la page ?"),
    ("q-titre-sobre", "Contenu et qualité", "Le titre principal ou le titre de la page évite-t-il d'exagérer ou d'être "
     "choquant ?"),
    ("q-favoris", "Contenu et qualité", "Est-ce le genre de page que vous aimeriez ajouter à vos favoris, partager avec "
     "un ami ou recommander ?"),
    ("q-papier", "Contenu et qualité", "Ce contenu pourrait-il apparaître dans un magazine, une encyclopédie ou un "
     "livre en version papier ?"),
    ("q-mieux-que-serp", "Contenu et qualité", "Le contenu offre-t-il des informations plus pertinentes que les autres "
     "pages dans les résultats de recherche ?"),
    ("q-fautes", "Contenu et qualité", "Le contenu présente-t-il des fautes d'orthographe ou des erreurs de style ?"),
    ("q-soin", "Contenu et qualité", "Le contenu a-t-il été créé avec soin ou semble-t-il avoir été rédigé à la hâte ?"),
    ("q-confiance", "Niveau d'expertise", "Le contenu présente-t-il les informations d'une manière qui suscite la "
     "confiance ? Par exemple, cite-t-il ses sources, est-il en mesure de prouver son niveau d'expertise, donne-t-il "
     "accès à la biographie de l'auteur ou fournit-il des informations générales sur les créateurs de la page ?"),
    ("q-autorite", "Niveau d'expertise", "Si un internaute analysait le contenu du site, aurait-il l'impression qu'il "
     "est fiable ou qu'il fait autorité dans son domaine spécifique ?"),
    ("q-expert", "Niveau d'expertise", "Ce contenu est-il écrit ou révisé par un expert ou un passionné qui connaît "
     "bien le sujet ?"),
    ("q-erreurs", "Niveau d'expertise", "Le contenu présente-t-il des erreurs factuelles facilement vérifiables ?"),
    ("q-audience", "People-first", "Votre entreprise ou votre site ont-ils une audience existante ou ciblée qui "
     "trouverait votre contenu utile si elle s'adressait directement à vous ?"),
    ("q-experience", "People-first", "Votre contenu démontre-t-il clairement une expertise et des connaissances sans "
     "égal (expertise acquise après avoir utilisé un produit ou un service, ou après avoir visité un lieu, par "
     "exemple) ?"),
    ("q-objectif-lecteur", "People-first", "Un internaute qui lit votre contenu se sentira-t-il suffisamment instruit "
     "sur un sujet pour atteindre son objectif ?"),
    ("q-benefice", "People-first", "Un internaute qui lit vos contenus aura-t-il l'impression d'en avoir bénéficié ?"),
    ("q-qui", "Qui, comment, pourquoi", "L'identité du créateur du contenu est-elle évidente pour les visiteurs ? Les "
     "pages qui devraient disposer d'une signature en ont-elles une ?"),
    ("q-comment", "Qui, comment, pourquoi", "L'utilisation de l'automatisation, y compris la génération par IA, "
     "est-elle évidente pour les visiteurs, et expliquez-vous comment et pourquoi elle a été utilisée ?"),
    ("q-pourquoi", "Qui, comment, pourquoi", "Pourquoi a-t-il été créé ?"),
]
# Questions où « oui » est le mauvais signe.
GRILLE_NEGATIVES = {"q-fautes", "q-erreurs"}
NEEDS_MET = ["echec", "faible", "moyen", "eleve", "total"]
PAGE_QUALITY = ["tres_faible", "faible", "moyenne", "elevee", "tres_elevee"]

COMPETITION_KEY = "competition_cache"
DISAGREE_KEY = "reviewer_disagreements"
OUR_HOST = "seo-avocat.fr"


def competition(ctx, keyword: str) -> dict:
    """Ce qui est déjà classé : page Google (cache DataForSEO, sans nouvel achat) + texte des 3 premiers concurrents."""
    from datetime import timedelta
    from urllib.parse import urlparse

    from . import article_tools, keywords

    k = (keyword or "").strip().lower()
    if not k:
        return {}
    cache = json.loads(ctx.db.get_kv(COMPETITION_KEY) or "{}")
    fresh_after = (ctx.today - timedelta(days=30)).isoformat()
    if cache.get(k, {}).get("jour", "") >= fresh_after:
        return cache[k]
    serp = json.loads(ctx.db.get_kv(keywords.SERP_CACHE_KEY) or "{}").get(k) or {}
    out = {"jour": ctx.today.isoformat(), "requete": k,
           "page_google": {x: serp.get(x) for x in ("resultats", "autres_questions", "reponse_ia_google") if serp.get(x)},
           "concurrents": []}
    fetch = getattr(ctx.site, "fetch", None)
    for r in serp.get("resultats", []) or []:
        url = r.get("url") or ""
        if not url or OUR_HOST in urlparse(url).netloc or not fetch:
            continue
        try:
            got = fetch(url)
        except Exception:  # noqa: BLE001 - un concurrent illisible ne bloque pas la relecture
            got = None
        if got is not None and got.status == 200 and got.html:
            text = article_tools.main_content(got.html, 6000)
            if len(text.split()) > 100:
                out["concurrents"].append({"position": r.get("position"), "url": url, "titre": r.get("titre"),
                                           "texte": text})
        if len(out["concurrents"]) == 3:
            break
    if out["page_google"] or out["concurrents"]:
        cache = {q: v for q, v in cache.items() if v.get("jour", "") >= fresh_after} | {k: out}
        ctx.db.set_kv(COMPETITION_KEY, json.dumps(cache, ensure_ascii=False))
    return out


def disagreements(db) -> list[dict]:
    return json.loads(db.get_kv(DISAGREE_KEY) or "[]")


def disagree(db, pid: int, regle_id: str, commentaire: str, today: str) -> bool:
    """Damien conteste une ligne du Relecteur : gardée comme jurisprudence pour les relectures suivantes."""
    p = db.get_proposal(pid)
    if not p or not commentaire.strip():
        return False
    revue = ((p["payload"].get("controle_google") or {}).get("revue") or {})
    line = next((c for c in revue.get("criteres", []) if c["regle_id"] == regle_id), None)
    if not line:
        return False
    items = disagreements(db)
    items.append({"date": today, "proposition": pid, "type": p["kind"], "regle_id": regle_id,
                  "statut_relecteur": line["statut"], "constat": line["constat"][:300],
                  "commentaire": commentaire.strip()[:500]})
    db.set_kv(DISAGREE_KEY, json.dumps(items[-40:], ensure_ascii=False))
    line["conteste"] = commentaire.strip()[:500]
    db.update_payload(pid, p["payload"])
    return True


def calibration(db, limit: int = 10) -> list[dict]:
    """Notes du Relecteur face aux résultats réels des articles à J+28 (clics, citations par les IA)."""
    from . import ai_visibility, impact

    impact.ensure_schema(db)
    ai_visibility.ensure_schema(db)
    out = []
    for row in db._conn.execute("SELECT * FROM impacts WHERE d28_json IS NOT NULL ORDER BY applied_on DESC"):
        p = db.get_proposal(row["proposal_id"]) or {}
        if p.get("kind") != "article_draft":
            continue
        d = p.get("payload") or {}
        revue = (d.get("controle_google") or {}).get("revue") or {}
        if not revue:
            continue
        cited = total = 0
        for q in d.get("questions_cles", []) or []:
            for r in db._conn.execute("SELECT score_json FROM ai_checks WHERE question = ? AND score_json IS NOT NULL",
                                      (q,)):
                total += 1
                sc = json.loads(r["score_json"])
                cited += bool(sc.get("cite") or sc.get("lien_site"))
        before, after = json.loads(row["baseline_json"] or "{}"), json.loads(row["d28_json"])
        out.append({"article": d.get("titre_h1"), "url": row["url"], "publie_le": row["applied_on"],
                    "notes_relecteur": {"besoin_satisfait": revue.get("besoin_satisfait"),
                                        "qualite_page": revue.get("qualite_page"), "verdict": revue.get("verdict")},
                    "resultat_j28": {"clics_14j": after.get("clics"), "clics_14j_avant": before.get("clics"),
                                     "impressions_14j": after.get("impressions"), "position": after.get("position"),
                                     "cite_par_les_ia": f"{cited}/{total} réponses" if total else "pas mesuré"}})
        if len(out) >= limit:
            break
    return out


BASELINE_KEY = "reviewer_baseline"


def baseline_due(ctx) -> bool:
    from datetime import date, timedelta

    cached = json.loads(ctx.db.get_kv(BASELINE_KEY) or "null")
    return ctx.gsc is not None and not (cached and date.fromisoformat(cached["jour"]) > ctx.today - timedelta(days=90))


def calibrate_existing(ctx, limit: int = 6) -> list[str]:
    """Calibrage de départ : le Relecteur note les articles déjà en ligne, comparés à leurs 90 derniers jours
    réels dans la Search Console. Une fois par trimestre (≈ 0,60 € pour 6 articles)."""
    from datetime import date, timedelta

    from . import article_tools, content_inventory, impact, tech_crawl

    cached = json.loads(ctx.db.get_kv(BASELINE_KEY) or "null")
    if cached and date.fromisoformat(cached["jour"]) > ctx.today - timedelta(days=90):
        return []
    if ctx.gsc is None:
        return []
    inv = (content_inventory.latest(ctx.db).get("inventaire") or {}).get("pages", [])
    urls = [r["url"] for r in inv if tech_crawl.is_article(r["url"])]
    if not urls:
        try:
            urls = [u for u in ctx.site.sitemap_urls() if tech_crawl.is_article(u)]
        except Exception:  # noqa: BLE001
            urls = []
    fetch = getattr(ctx.site, "fetch", None)
    out = []
    for url in urls[:limit]:
        got = fetch(url) if fetch else None
        if got is None or got.status != 200 or not got.html:
            continue
        text = article_tools.main_content(got.html, 30000)
        title = re.search(r"<title[^>]*>(.*?)</title>", got.html, re.S | re.I)
        rv = review(ctx, "article déjà publié (calibrage : notes seulement, rien ne sera corrigé)",
                    {"url": url, "texte": text})
        res = impact.page_metrics(ctx.gsc, url, ctx.today - timedelta(days=93), ctx.today - timedelta(days=3))
        out.append({"article": (title.group(1).strip() if title else url)[:120], "url": url,
                    "notes_relecteur": {"besoin_satisfait": rv.get("besoin_satisfait"),
                                        "qualite_page": rv.get("qualite_page"), "verdict": rv.get("verdict")},
                    "resultat_90j": {k: res.get(k) for k in ("clics", "impressions", "ctr", "position")}})
    if not out:
        return []
    ctx.db.set_kv(BASELINE_KEY, json.dumps({"jour": ctx.today.isoformat(), "articles": out}, ensure_ascii=False))
    return [f"Relecteur Google calibré sur {len(out)} article(s) déjà en ligne"]


def baseline(db) -> list[dict]:
    return (json.loads(db.get_kv(BASELINE_KEY) or "null") or {}).get("articles", [])


def _reviewer_memory(db) -> str:
    parts = []
    dis = disagreements(db)[-15:]
    if dis:
        parts.append("## Jurisprudence de Damien (lignes de tes relectures qu'il a contestées)\nNe refais pas ces "
                     "erreurs ; applique son raisonnement aux cas semblables.\n" + "\n".join(
                         f"- {x['date']} [{x['regle_id']}] tu avais dit « {x['statut_relecteur']} » : {x['constat']} → "
                         f"Damien : {x['commentaire']}" for x in dis))
    base = baseline(db)
    if base:
        parts.append("## Calibrage : tes notes sur les articles déjà en ligne face à leurs 90 derniers jours\n"
                     "Un article que tu notes haut mais qui ne fait ni clics ni impressions doit te rendre plus "
                     "exigeant (et inversement).\n" + json.dumps(base, ensure_ascii=False))
    cal = calibration(db)
    if cal:
        parts.append("## Tes notes passées face aux résultats réels à J+28\nSi tes notes élevées ne donnent pas de "
                     "résultats (ou l'inverse), ajuste ta sévérité.\n" + json.dumps(cal, ensure_ascii=False))
    return "\n\n".join(parts)


def review(ctx, scope: str, content: dict, keyword: str = "", only: list[str] | None = None,
           previous: list[dict] | None = None) -> dict:
    """Relecteur Google : règles « revue » (passage cité + gravité), grille officielle, notes besoin / qualité,
    comparaison avec ce qui est déjà classé. `only` = contre-vérification des seules règles à corriger."""
    from .agents.schemas import GoogleRecheck, GoogleReview

    system = ctx.system_prompt("google_reviewer") + "\n\n" + for_prompt(ctx.db)
    memory = _reviewer_memory(ctx.db)
    if memory:
        system += "\n\n" + memory
    if only:
        prompt = (f"Contre-vérification après correction ({scope}). Ces points étaient à corriger :\n"
                  + "\n".join(f"- [{c['regle_id']}] « {c.get('extrait', '')} » : {c['constat']} → {c['correction']}"
                               for c in previous or [] if c["regle_id"] in only)
                  + "\n\nPour chaque id, dis si c'est maintenant ok dans le contenu corrigé ci-dessous.\n\n"
                  + json.dumps(content, ensure_ascii=False, indent=1))
        out = ctx.llm.structured(system=system, prompt=prompt, schema=GoogleRecheck, effort="low", max_tokens=4000)
        return out.model_dump()
    ids = [r["id"] for r in all_rules(ctx.db) if "revue" in r["application"]]
    comp = competition(ctx, keyword) if keyword else {}
    prompt = (f"Contenu à relire : {scope}.\nRègles à juger (une ligne par id, dans cet ordre) : {', '.join(ids)}.\n"
              "Grille officielle de Google (une réponse par id) :\n"
              + "\n".join(f"- [{i}] {q}" for i, _, q in GRILLE) + "\n\n")
    if comp.get("concurrents") or comp.get("page_google"):
        prompt += ("## Ce qui est déjà classé sur « " + keyword + " » (à comparer pour juger l'originalité, la "
                   "complétude et q-mieux-que-serp)\n" + json.dumps(comp, ensure_ascii=False)[:30000] + "\n\n")
    else:
        prompt += ("(Page Google et concurrents indisponibles : dis-le dans la comparaison et ne note pas "
                   "q-mieux-que-serp au-delà de « partiel ».)\n\n")
    prompt += "## Contenu\n" + json.dumps(content, ensure_ascii=False, indent=1)
    out = ctx.llm.structured(system=system, prompt=prompt, schema=GoogleReview, effort="medium", max_tokens=16000)
    rv = out.model_dump()
    rv["comparaison"]["source"] = (f"{len(comp.get('concurrents', []))} page(s) concurrente(s) lue(s)"
                                   if comp.get("concurrents") else "sans page concurrente")
    return rv


def must_fix(review_: dict | None) -> list[dict]:
    """Ce qui part en correction automatique : bloquant et important. Le mineur est seulement montré."""
    return [c for c in (review_ or {}).get("criteres", [])
            if c["statut"] == "a_corriger" and c.get("gravite") in ("bloquant", "important")]


def apply_recheck(review_: dict, recheck: dict) -> dict:
    after = {c["regle_id"]: c for c in recheck.get("points", [])}
    for c in review_.get("criteres", []):
        if c["regle_id"] in after:
            c["apres_correction"] = "corrigé" if after[c["regle_id"]]["corrige"] else "toujours à corriger"
            c["constat_apres"] = after[c["regle_id"]]["constat"]
    left = [c for c in review_.get("criteres", []) if c.get("apres_correction") == "toujours à corriger"]
    review_["contre_verification"] = {"verifies": len(after), "restants": len(left)}
    return review_


def to_fix(review_: dict | None) -> list[dict]:
    return [{"code": f"google:{c['regle_id']}", "message": f"Règle Google « {c['regle_id']} » "
             f"({c.get('gravite') or 'important'}) : « {c.get('extrait', '')} » {c['constat']} → {c['correction']}",
             "corrigeable": True, "bloquant": False}
            for c in must_fix(review_)]


def add_rules(db, rules: list[dict], today: str) -> int:
    extra = json.loads(db.get_kv(EXTRA_KEY) or "[]")
    known = {r["id"] for r in all_rules(db)}
    n = 0
    for r in rules:
        rid = r.get("id") or "maj-" + re.sub(r"[^a-z0-9]+", "-", _ascii(r["regle"]))[:40].strip("-")
        if rid in known:
            continue
        extra.append({"id": rid, "famille": r.get("famille") or "Mise à jour Google", "regle": r["regle"],
                      "application": "revue", "source": r.get("source", ""), "ajoutee_le": today})
        known.add(rid)
        n += 1
    db.set_kv(EXTRA_KEY, json.dumps(extra, ensure_ascii=False))
    return n

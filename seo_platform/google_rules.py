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
    ("mesure-business", "Mesure", "Mesurer des résultats business (rendez-vous), pas seulement des clics.", "code", GUIDE26),
]

EXAGGERATION = ["meilleur", "meilleure", "n°1", "no 1", "numero 1", "numéro 1", "incroyable", "garanti", "garantie",
                "100 %", "100%", "secret", "choc", "jamais vu", "ultime", "révolutionnaire", "imbattable", "leader"]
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


def review(ctx, scope: str, content: dict) -> dict:
    """Relecteur Google : chaque règle « revue » est jugée ok / à corriger / non applicable."""
    from .agents.schemas import GoogleReview

    ids = [r["id"] for r in all_rules(ctx.db) if "revue" in r["application"]]
    prompt = (f"Contenu à relire : {scope}.\nRègles à juger (une ligne par id, dans cet ordre) : {', '.join(ids)}.\n\n"
              + json.dumps(content, ensure_ascii=False, indent=1))
    out = ctx.llm.structured(system=ctx.system_prompt("google_reviewer") + "\n\n" + for_prompt(ctx.db),
                             prompt=prompt, schema=GoogleReview, effort="medium", max_tokens=12000)
    return out.model_dump()


def to_fix(review_: dict | None) -> list[dict]:
    return [{"code": f"google:{c['regle_id']}", "message": f"Règle Google « {c['regle_id']} » : {c['constat']} "
             f"→ {c['correction']}", "corrigeable": True, "bloquant": False}
            for c in (review_ or {}).get("criteres", []) if c["statut"] == "a_corriger"]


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

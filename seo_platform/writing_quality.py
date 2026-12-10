"""Qualité d'écriture pour Google et ses réponses IA, vérifiée par le code (sans IA, sans coût).

Ce que Google demande (et ce qui fait qu'un passage est repris dans un résumé IA) : une réponse claire
qui tient seule, le bon format pour l'intention, des faits sourcés, l'expérience vécue, une lecture facile.
Pas d'astuce « spéciale IA » ni de découpage artificiel (règle ia-pas-de-special).

Chaque contrôle renvoie des alertes au format « Règle Google « id » : constat » ; elles passent dans la
correction ciblée du Writer, puis ce qui reste s'affiche à Damien avec le score de lisibilité.
"""
from __future__ import annotations

import re
from html import unescape

from . import google_rules

GUIDE = """## Écrire pour être choisi par Google et cité par les réponses IA
Il n'existe pas d'astuce « spéciale IA » (pas de llms.txt, pas de découpage artificiel) : ce qui est repris,
c'est une réponse claire, fiable et introuvable ailleurs. Concrètement :
- **La réponse d'abord.** Formule les H2 comme la question que se pose l'avocat. Juste en dessous, un
  paragraphe de 40 à 60 mots qui y répond complètement, puis le détail (exemples, étapes, nuances).
  Le chapô (3 phrases au plus) donne la réponse principale dès la première phrase.
- **Des sections qui tiennent seules.** Chaque réponse nomme son sujet (« Le référencement d'un cabinet
  d'avocats… ») au lieu de « Cela… » ou « Comme vu plus haut… » : un extrait doit se comprendre hors de l'article.
- **Le bon format pour l'intention.** Comparer → tableau (<table> avec une ligne <th>). Étapes, méthode,
  procédure → liste numérotée (<ol>). Notion à expliquer → définition en une phrase « X est… ». Points à ne
  pas oublier → liste à puces. Suis ce que montre la vraie page Google du brief (serp).
- **Des faits citables.** Chaque chiffre porte sa source et sa date dans la même phrase (« selon la Search
  Console de seo-avocat.fr, novembre 2026, … »). Nomme SEO Scale, Damien Gendron, la matière, la ville.
- **L'expérience vécue.** Les réponses de Damien et les preuves du brief ont leur propre section (« Ce que nous
  constatons chez les cabinets que nous accompagnons »), avec le cas concret : c'est ce qui te rend citable.
- **Une lecture facile pour un avocat pressé.** Phrases de 15 à 20 mots en moyenne, aucune au-delà de 35.
  Explique tout terme technique à sa première apparition (« le maillage interne, c'est-à-dire les liens entre
  vos pages »).
- **questions_cles** : les 2 questions qu'un avocat poserait à une IA et auxquelles cet article répond le mieux.
"""


BACKREF = re.compile(r"\b(comme (?:vu|évoqué|indiqué|mentionné|expliqué|dit)|ci-dessus|plus haut|précédemment|"
                     r"dans la section précédente)\b", re.I)
VAGUE_START = re.compile(r"^(cela|ceci|ça|il|elle|ils|elles|ce dernier|cette dernière|celui-ci|celle-ci|ainsi|"
                         r"de plus|en effet|par ailleurs)\b", re.I)
JARGON = ["serp", "backlink", "backlinks", "netlinking", "crawl", "crawler", "e-e-a-t", "eeat", "ctr", "longue traîne",
          "maillage interne", "balise title", "balise canonical", "canonical", "indexation", "nofollow", "snippet",
          "featured snippet", "core web vitals", "schema.org", "données structurées", "search console"]
EXPLAIN = re.compile(r"\(|c'est-à-dire|autrement dit|soit |:|désigne|signifie|c'est le|c'est la|ce sont", re.I)
COMPARE = re.compile(r"\bcompar|\bvs\b|\bversus\b|\bou bien\b|différence|choisir entre|que choisir|lequel|laquelle", re.I)
STEPS = re.compile(r"\bétapes?\b|procédure|méthode|marche à suivre|checklist|plan d'action", re.I)
DEFINE = re.compile(r"qu'est-ce|définition|c'est quoi|\bdéfinir\b", re.I)
SOURCE_HINT = re.compile(r"selon|d'après|source|<a\s|\(20\d\d|\b20\d\d\b|étude|baromètre|search console|"
                         r"nos clients|chez nos|nous avons|j'ai|cabinet accompagné", re.I)
FIGURE = re.compile(r"\d+(?:[,.]\d+)?\s?(?:%|€|k€|euros?)", re.I)

FORMAT_RULES = {
    "comparaison": ("<table", "un tableau comparatif (<table> avec <th>)"),
    "etapes": ("<ol", "une liste numérotée (<ol>) des étapes"),
    "definition": (None, "une définition en une phrase (« X est… ») au début de la section concernée"),
}


def _plain(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html or ""))).strip()


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+(?=[A-ZÀ-ÖØ-Þ«\"0-9])", text) if len(s.split()) >= 3]


def sections(body_html: str) -> list[dict]:
    """Découpe le corps par H2 : titre et premier bloc qui suit."""
    parts = re.split(r"<h2\b[^>]*>(.*?)</h2>", body_html or "", flags=re.S | re.I)
    out = []
    for i in range(1, len(parts), 2):
        content = parts[i + 1] if i + 1 < len(parts) else ""
        first = re.search(r"<(p|ul|ol|table)\b[^>]*>(.*?)</\1>", content, flags=re.S | re.I)
        out.append({"h2": _plain(parts[i]), "premier_type": first.group(1).lower() if first else "",
                    "premier": _plain(first.group(2)) if first else "", "contenu": content})
    return out


def expected_formats(brief: dict) -> list[str]:
    """Formats que l'intention réclame, d'après la requête, l'intention, la SERP et le plan du brief."""
    text = " ".join(str(brief.get(k, "")) for k in ("mot_cle_principal", "titre"))
    text += " " + " ".join(str(x) for x in brief.get("plan", []) or [])
    out = []
    if COMPARE.search(text):
        out.append("comparaison")
    if STEPS.search(text):
        out.append("etapes")
    if DEFINE.search(text):
        out.append("definition")
    return out


def _passage_present(passage: str, body_text: str) -> bool:
    ws = set(google_rules.words(passage))
    if not ws:
        return True
    return len(ws & set(google_rules.words(body_text))) / len(ws) >= 0.6


def check(draft: dict, brief: dict) -> tuple[list[str], dict]:
    """Alertes d'écriture + score de lisibilité affiché sur la carte de l'article."""
    body = draft.get("corps_html", "")
    text = _plain(body)
    out: list[str] = []
    g = lambda rule, msg: out.append(f"Règle Google « {rule} » : {msg}")  # noqa: E731

    # A. La réponse d'abord, qui tient seule
    secs = sections(body)
    direct = 0
    for s in secs:
        first = s["premier"]
        n = len(first.split())
        ok = s["premier_type"] == "p" and 15 <= n <= 70 and not BACKREF.search(first) \
            and not VAGUE_START.search(first)
        direct += ok
        if s["premier_type"] != "p" or n < 15:
            g("reponse-directe", f"sous « {s['h2']} », commence par une réponse de 40 à 60 mots avant la liste "
                                 "ou le détail.")
        elif n > 70:
            g("reponse-directe", f"sous « {s['h2']} », la première réponse fait {n} mots : donne l'essentiel en "
                                 "60 mots, le détail ensuite.")
        elif BACKREF.search(first) or VAGUE_START.search(first):
            g("passage-autonome", f"sous « {s['h2']} », la réponse renvoie au reste de l'article "
                                  f"(« {first[:50]}… ») : elle doit se comprendre seule, en nommant le sujet.")
    backrefs = BACKREF.findall(text)
    if len(backrefs) > 1:
        g("passage-autonome", f"{len(backrefs)} renvois du type « comme vu plus haut » : chaque section doit se "
                              "comprendre seule.")
    chapo_s = sentences(draft.get("chapo", ""))
    if len(chapo_s) > 3:
        g("reponse-directe", f"le chapô fait {len(chapo_s)} phrases : 3 au plus, avec la réponse dès la première.")

    # B. Le bon format pour l'intention
    formats = expected_formats(brief)
    for f in formats:
        tag, label = FORMAT_RULES[f]
        if tag and tag not in body.lower():
            g("format-intention", f"l'intention appelle {label}.")
        if f == "definition" and not re.search(r"\b(est|sont|désigne|consiste)\b", " ".join(
                s["premier"] for s in secs[:2]) or text[:400], re.I):
            g("format-intention", f"l'intention appelle {label}.")
    for t in re.findall(r"<table\b.*?</table>", body, flags=re.S | re.I):
        if "<th" not in t.lower():
            g("format-intention", "tableau sans ligne d'en-tête (<th>) : Google et les IA lisent mal les colonnes.")

    # C. Passages faciles à citer : chiffres sourcés, entités nommées, passages du brief
    unsourced = [s for s in sentences(text) if FIGURE.search(s) and not SOURCE_HINT.search(s)]
    if unsourced:
        g("passage-source", f"{len(unsourced)} chiffre(s) sans source ni date dans la même phrase, ex. "
                            f"« {unsourced[0][:90]} ».")
    if "seo scale" not in text.lower():
        g("passage-entites", "SEO Scale n'est jamais nommé : écris le nom plutôt que « nous » au moins une fois.")
    missing = [p for p in brief.get("passages_citables", []) or [] if not _passage_present(p, text)]
    if missing:
        g("passage-citable", f"{len(missing)} passage(s) citable(s) du brief absent(s), ex. « {missing[0][:90]} ».")
    unanswered = [q for q in brief.get("questions_ia", []) or []
                  if not _passage_present(q, " ".join(s["h2"] for s in secs) + " " + " ".join(
                      f["question"] for f in draft.get("faq", [])))]
    if unanswered:
        g("passage-citable", f"question(s) posée(s) aux IA sans section ni FAQ dédiée : « {unanswered[0][:90]} ».")

    # D. L'expérience vécue de Damien
    answers = brief.get("reponses_damien") or []
    unused = [a for a in answers if a.get("reponse", "").strip() and not _passage_present_loose(a["reponse"], text)]
    if unused:
        g("eeat-experience", f"{len(unused)} réponse(s) de Damien peu ou pas reprise(s) : c'est l'information que "
                             "personne d'autre n'a, donne-lui une section.")

    # E. Lisibilité
    ss = sentences(text)
    lengths = [len(s.split()) for s in ss] or [0]
    avg = sum(lengths) / len(lengths)
    long_s = [s for s, n in zip(ss, lengths) if n > 35]
    jargon = sorted({j for j in JARGON if re.search(rf"(?<![\w-]){re.escape(j)}(?![\w-])", text, re.I)
                     and not any(EXPLAIN.search(s) for s in ss if re.search(rf"(?<![\w-]){re.escape(j)}(?![\w-])",
                                                                            s, re.I))})
    if avg > 22:
        g("structure-lisible", f"phrases de {avg:.0f} mots en moyenne : vise 15 à 20.")
    if len(long_s) > 2:
        g("structure-lisible", f"{len(long_s)} phrases de plus de 35 mots, ex. « {long_s[0][:80]}… ».")
    if jargon:
        g("structure-lisible", "jargon jamais expliqué pour un avocat : " + ", ".join(jargon) + ".")

    score = {
        "mots_par_phrase": round(avg, 1), "phrases_longues": len(long_s), "jargon": jargon,
        "reponses_directes": f"{direct}/{len(secs)}", "formats_attendus": formats,
        "chiffres_non_sources": len(unsourced),
    }
    return out, score


def _passage_present_loose(passage: str, body_text: str) -> bool:
    ws = set(google_rules.words(passage))
    return not ws or len(ws & set(google_rules.words(body_text))) / len(ws) >= 0.35


TABLE_STYLES = {
    "table": "width:100%;border-collapse:collapse;margin:24px 0;font-size:15px;color:#1e2021",
    "th": "background:#1e2021;color:#ffffff;text-align:left;padding:12px 14px;font-weight:600",
    "td": "border-bottom:1px solid #e4e4df;padding:12px 14px;vertical-align:top",
}


def style_tables(html: str) -> str:
    """Tableaux aux couleurs du design system (collés dans un bloc Embed Webflow)."""
    for tag, css in TABLE_STYLES.items():
        html = re.sub(rf"<{tag}(?![\w-])(?![^>]*style=)", f'<{tag} style="{css}"', html, flags=re.I)
    return html

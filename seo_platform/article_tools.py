"""Outils sans IA pour le Content Writer : texte principal d'une page, livrable Webflow, faits à vérifier,
corrections ciblées."""
from __future__ import annotations

import json
import re
import unicodedata
from html import escape, unescape
from html.parser import HTMLParser

CTA_MARK = "<!--CTA-->"
SKIP_TAGS = {"nav", "header", "footer", "script", "style", "noscript", "form", "svg"}
SKIP_CLASSES = ("w-nav", "navbar", "footer", "nav-", "menu")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCKS = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "p": "", "li": "- ", "blockquote": "> "}


class _Main(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[bool] = []  # True = élément à ignorer (navigation, pied de page…)
        self.lines: list[str] = []
        self.cur: list[str] | None = None
        self.prefix = ""

    def _skipping(self) -> bool:
        return any(self.stack)

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        cls = (dict(attrs).get("class") or "").lower()
        role = (dict(attrs).get("role") or "").lower()
        skip = tag in SKIP_TAGS or role in ("navigation", "banner", "contentinfo") or \
            any(c in cls for c in SKIP_CLASSES)
        self.stack.append(skip)
        if tag in BLOCKS and not self._skipping():
            self._flush()
            self.cur, self.prefix = [], BLOCKS[tag]

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if tag in BLOCKS:
            self._flush()
        if self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if self.cur is not None and not self._skipping():
            self.cur.append(data)

    def _flush(self):
        if self.cur is not None:
            t = re.sub(r"\s+", " ", "".join(self.cur)).strip()
            if t:
                self.lines.append(self.prefix + t)
        self.cur = None


def main_content(html: str, limit: int = 30000) -> str:
    """Texte principal d'une page (titres, paragraphes, listes), sans menu ni pied de page."""
    p = _Main()
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # noqa: BLE001 - HTML cassé : on garde ce qui a été lu
        pass
    p._flush()
    return "\n".join(p.lines)[:limit]


# ---- Livrable Webflow --------------------------------------------------------------

def author_name(signature: str) -> str:
    return re.split(r"[,(–-]", signature or "", maxsplit=1)[0].strip() or "Damien Gendron"


def cta_box(site_url: str) -> str:
    """Encadré aux couleurs du design system (fond lime-50, bordure lime-300, bouton lime, texte neutral-950)."""
    url = site_url.rstrip("/") + "/#rdv"
    return ('<div class="encadre-analyse" style="background:#fbfdf4;border:1px solid #c8e56a;border-radius:16px;'
            'padding:28px;margin:32px 0;font-family:Archivo,Arial,sans-serif;color:#1e2021">'
            '<p style="margin:0 0 8px;font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;'
            'color:#587219">Analyse offerte</p>'
            '<p style="margin:0 0 8px;font-size:20px;font-weight:600;line-height:1.3">Votre cabinet est-il visible '
            "quand un client cherche un avocat dans votre matière ?</p>"
            '<p style="margin:0 0 20px;font-size:15px;line-height:1.6;color:#5c615d">Je fais l\'analyse gratuitement : '
            "positions, concurrents, potentiel de dossiers. Un seul cabinet par matière et par ressort.</p>"
            f'<a href="{url}" style="display:inline-block;background:#c8e56a;color:#1e2021;font-weight:600;'
            'font-size:15px;padding:12px 22px;border-radius:999px;text-decoration:none">Réserver mon analyse offerte'
            "</a></div>")


def author_box(signature: str) -> str:
    return ('<div class="bloc-auteur" style="background:#f5f5f3;border:1px solid #e4e4df;border-radius:16px;'
            'padding:20px 24px;margin-top:40px;font-family:Archivo,Arial,sans-serif;color:#1e2021">'
            f'<p style="margin:0 0 4px;font-size:15px;font-weight:600">Rédigé par {escape(author_name(signature))}</p>'
            f'<p style="margin:0;font-size:14px;line-height:1.6;color:#5c615d">{escape(signature)}</p></div>')


def faq_html(faq: list[dict]) -> str:
    if not faq:
        return ""
    return "<h2>Questions fréquentes</h2>" + "".join(
        f"<h3>{escape(q['question'])}</h3><p>{escape(q['reponse'])}</p>" for q in faq)


def with_cta(body: str, site_url: str) -> str:
    """Place l'encadré là où le rédacteur a mis <!--CTA--> ; à défaut, après l'introduction et à la fin."""
    box = cta_box(site_url)
    if CTA_MARK in body:
        return body.replace(CTA_MARK, box)
    m = re.search(r"</p>", body, flags=re.I)
    body = body[:m.end()] + box + body[m.end():] if m else box + body
    return body + box


def webflow_package(draft: dict, *, site_url: str, url: str, today: str, update: bool) -> dict:
    from .writing_quality import style_tables

    body = with_cta(style_tables(draft["corps_html"]), site_url) + faq_html(draft.get("faq", [])) + author_box(
        draft.get("signature_auteur", ""))
    ld = {"@context": "https://schema.org", "@type": "BlogPosting", "headline": draft["titre_h1"][:110],
          "description": draft["meta_description"], "inLanguage": "fr-FR", "mainEntityOfPage": url,
          "author": {"@type": "Person", "name": author_name(draft.get("signature_auteur", ""))},
          "publisher": {"@type": "Organization", "name": "SEO Scale", "url": site_url}}
    ld["dateModified" if update else "datePublished"] = today
    return {
        "corps_html": body,
        "head_code": '<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False, indent=1) + "</script>",
        "reglages": {"slug": draft["slug"], "title": draft["meta_title"], "meta_description": draft["meta_description"],
                     "og_title": draft["titre_h1"], "url": url},
    }


# ---- Faits à vérifier -------------------------------------------------------------

UNITS = r"(?:\s?(?:%|€|euros?|k€|mois|jours?|ans?|années|semaines?|dossiers?|clients?|cabinets?|avocats?|fois|heures?|minutes?|visites?|clics?|appels?|rendez-vous|places?|positions?))?"
NUM = re.compile(r"(?<![\w/])(\d+(?:[ .,]\d+)*)" + UNITS, re.I)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[\s  ]", "", s)


def unverified_facts(body_html: str, corpus: str) -> list[dict]:
    """Chiffres de l'article absents du brief, des réponses de Damien et des sources : à vérifier par lui."""
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", body_html)))
    known = _norm(corpus)
    out, seen = [], set()
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        for m in NUM.finditer(sentence):
            n = m.group(1)
            digits = re.sub(r"[ .,]", "", n)
            if len(digits) == 4 and digits.startswith("20"):  # années
                continue
            if digits in ("1", "2", "3") and not m.group(0)[len(n):].strip():  # petits nombres sans unité
                continue
            if _norm(n) in known or digits in re.sub(r"\D", " ", known).split():
                continue
            key = (m.group(0).strip(), sentence[:60])
            if key in seen:
                continue
            seen.add(key)
            out.append({"chiffre": m.group(0).strip(), "phrase": sentence.strip()[:300]})
    return out[:15]


def highlight(body_html: str, facts: list[dict]) -> str:
    for f in facts:
        body_html = body_html.replace(f["chiffre"], f'<mark title="à vérifier">{f["chiffre"]}</mark>', 1)
    return body_html


# ---- Corrections ciblées ----------------------------------------------------------

def apply_replacements(draft: dict, replacements: list[dict]) -> list[dict]:
    """Applique chaque remplacement exact dans le corps, le chapô ou la FAQ. Renvoie le journal."""
    log = []
    for r in replacements:
        avant, apres = r.get("avant", ""), r.get("apres", "")
        done = False
        if avant and avant in draft["corps_html"]:
            draft["corps_html"] = draft["corps_html"].replace(avant, apres, 1)
            done = True
        elif avant and avant in draft.get("chapo", ""):
            draft["chapo"] = draft["chapo"].replace(avant, apres, 1)
            done = True
        else:
            for q in draft.get("faq", []):
                if avant and avant in q["reponse"]:
                    q["reponse"] = q["reponse"].replace(avant, apres, 1)
                    done = True
                    break
        log.append({"avant": avant, "apres": apres, "raison": r.get("raison", ""), "applique": done})
    return log

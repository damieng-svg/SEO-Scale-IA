"""Contrôle technique du site, sans IA (donc gratuit) : explore le site comme Google, relève les
problèmes, calcule un score de santé et compare avec le contrôle précédent pour repérer les régressions.

Chaque problème a un code, une gravité et la marche à suivre dans Webflow.
"""
from __future__ import annotations

import json
from collections import Counter, deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

MAX_PAGES = 200
ASSET_EXT = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".zip", ".mp4", ".css", ".js", ".xml")
SNAPSHOT_KEY, PREVIOUS_KEY = "tech_crawl", "tech_crawl_prev"
TITLE_MAX, META_MAX, THIN_WORDS = 60, 155, 300
UTILITY_PATHS = ("contact", "mentions", "cgv", "confidentialite", "politique", "legal", "merci", "404")

# Robots qui alimentent les moteurs de réponse : les bloquer coupe le site de ces IA.
SEARCH_BOTS = {
    "Googlebot": "Google",
    "Bingbot": "Bing (et donc ChatGPT, Copilot)",
    "OAI-SearchBot": "ChatGPT (recherche)",
    "ChatGPT-User": "ChatGPT (lecture de page à la demande)",
    "PerplexityBot": "Perplexity",
    "Claude-SearchBot": "Claude (recherche)",
    "MistralAI-User": "Mistral Le Chat",
}
# Robots d'entraînement : les bloquer est un choix, pas une erreur.
TRAINING_BOTS = ("GPTBot", "ClaudeBot", "Google-Extended", "Applebot-Extended", "CCBot")
BOT_UA = {
    "OAI-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.3; +https://openai.com/searchbot",
    "PerplexityBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
    "Bingbot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm) Chrome/116.0.1938.76 Safari/537.36",
}

# code -> (gravité, libellé, marche à suivre dans Webflow)
ISSUES: dict[str, tuple[str, str, str]] = {
    "erreur_http": ("critique", "Page en erreur (4xx/5xx)",
                    "Si la page a été supprimée ou renommée : Site settings > Publishing > 301 Redirects, ajoute "
                    "l'ancienne URL vers la page la plus proche, puis Publish. Corrige aussi les liens qui pointaient dessus."),
    "lien_casse": ("important", "Lien interne vers une page en erreur",
                   "Ouvre la page qui contient le lien dans le Designer, sélectionne le lien (Navigator), ouvre ses "
                   "Link settings et remplace l'URL par la bonne page, puis Publish."),
    "lien_redirige": ("mineur", "Lien interne vers une URL redirigée",
                      "Dans le Designer, remplace l'URL du lien par l'URL finale (sans redirection), puis Publish."),
    "noindex": ("critique", "Page du sitemap marquée « noindex » : Google ne l'indexe pas",
                "Pages > roue de la page > SEO Settings : active « Sitemap indexing ». Vérifie aussi qu'aucun "
                "<meta name=\"robots\" content=\"noindex\"> n'est dans Page settings > Custom code ou Site settings > Custom code. Publish."),
    "canonique_autre": ("important", "La balise canonique pointe vers une autre URL",
                        "Pages > roue de la page > SEO Settings > Canonical URL : mets l'URL de la page elle-même "
                        "(ou laisse vide). Vérifie Site settings > SEO > Global canonical tag URL = https://www.seo-avocat.fr. Publish."),
    "sitemap_non_indexable": ("important", "URL du sitemap redirigée ou non indexable",
                              "Le sitemap ne doit lister que des pages finales indexables : désactive « Sitemap indexing » "
                              "sur la page redirigée (Pages > SEO Settings) ou corrige la redirection. Publish."),
    "hors_sitemap": ("mineur", "Page indexable absente du sitemap",
                     "Pages > roue de la page > SEO Settings : active « Sitemap indexing », puis Publish."),
    "title_absent": ("important", "Title absent",
                     "Pages > roue de la page > SEO Settings > Title Tag. Je peux te proposer un title (mission meta)."),
    "title_trop_long": ("mineur", f"Title de plus de {TITLE_MAX} caractères (coupé dans Google)",
                        "Pages > roue de la page > SEO Settings > Title Tag : raccourcis, mot-clé au début."),
    "title_duplique": ("important", "Title identique sur plusieurs pages",
                       "Pages > SEO Settings de chaque page concernée : un title unique par page, avec sa requête propre."),
    "meta_absente": ("mineur", "Meta description absente",
                     "Pages > roue de la page > SEO Settings > Meta Description."),
    "meta_trop_longue": ("mineur", f"Meta description de plus de {META_MAX} caractères",
                         "Pages > roue de la page > SEO Settings > Meta Description : raccourcis."),
    "meta_dupliquee": ("mineur", "Meta description identique sur plusieurs pages",
                       "Pages > SEO Settings de chaque page concernée : une meta propre à chaque page."),
    "h1_absent": ("important", "Pas de titre H1",
                  "Designer : sélectionne le titre principal de la page > barre de réglages du Heading : choisis H1. Publish."),
    "h1_multiple": ("mineur", "Plusieurs titres H1",
                    "Designer : garde un seul H1 (le titre principal) et passe les autres en H2 dans les réglages du Heading."),
    "alt_manquant": ("mineur", "Images sans texte alternatif",
                     "Designer : sélectionne l'image > onglet Settings (roue) > Alt text : décris l'image en une phrase "
                     "(ou coche « Decorative » si elle est purement décorative). Pour une image réutilisée, renseigne l'alt "
                     "dans le panneau Assets. Publish."),
    "jsonld_absent": ("important", "Aucune donnée structurée (JSON-LD)",
                      "Je te prépare le bloc JSON-LD à coller : Pages > roue de la page > Custom code > Inside <head> tag, "
                      "puis Save et Publish."),
    "jsonld_invalide": ("important", "Donnée structurée JSON-LD illisible (JSON invalide)",
                        "Pages > roue de la page > Custom code : corrige ou remplace le bloc <script type=\"application/ld+json\">, "
                        "puis vérifie-le sur https://validator.schema.org."),
    "lang_absent": ("mineur", "Langue de la page non déclarée (attribut lang)",
                    "Site settings > Localization : définis le français comme langue principale. Publish."),
    "orpheline": ("important", "Page orpheline : aucun lien interne n'y mène",
                  "Ajoute un lien vers cette page depuis une page proche (article lié, accueil, pied de page) dans le "
                  "Designer, avec un texte de lien descriptif. Publish."),
    "profondeur": ("mineur", "Page à plus de 3 clics de l'accueil",
                   "Ajoute un lien vers cette page depuis l'accueil ou une page de niveau 1 (menu, pied de page, blog)."),
    "contenu_pauvre": ("mineur", f"Contenu de moins de {THIN_WORDS} mots",
                       "Page à enrichir ou à fusionner : je peux confier un brief au Content Strategist."),
    "lente": ("mineur", "Réponse serveur lente (plus de 1,5 s)",
              "Souvent passager sur Webflow : si ça se répète, allège la page (images, scripts tiers)."),
    "robot_bloque": ("critique", "robots.txt bloque un moteur ou une IA de recherche",
                     "Site settings > SEO > robots.txt : retire la règle « Disallow » qui vise ce robot, puis Publish."),
    "robot_refuse": ("important", "Le serveur refuse un robot d'IA (réponse 403/429)",
                     "Le blocage vient du pare-feu ou d'un outil anti-robots, pas du robots.txt : vérifie Site settings > "
                     "Security (protection contre les robots) ou ton CDN, et autorise ce robot."),
    "og_absent": ("mineur", "Pas de titre ou d'image Open Graph (partages LinkedIn)",
                  "Pages > roue de la page > Open Graph Settings : renseigne le titre, la description et l'image."),
    "vitesse_mauvaise": ("important", "Core Web Vitals mauvais sur mobile",
                         "Voir le détail PageSpeed : en général, compresser les images (WebP, lazy load dans les réglages "
                         "de l'image), retirer les scripts tiers inutiles (Site settings > Custom code), limiter les animations."),
    "vitesse_moyenne": ("mineur", "Performance mobile à améliorer",
                        "Voir le détail PageSpeed : images trop lourdes, scripts tiers, polices."),
    "sans_lien_offre": ("important", "Article sans lien dans le texte vers une page qui vend (accueil, étude de cas, contact)",
                        "Dans le Designer, ajoute dans le corps de l'article un lien vers l'accueil ou l'étude de cas, avec une "
                        "ancre descriptive (ex. « agence SEO pour avocats »). Je te propose chaque semaine les phrases exactes."),
    "sans_cta": ("important", "Page sans aucun moyen de réserver ou de contacter",
                 "Ajoute un bouton « Mon analyse offerte » (lien vers /#rdv) dans la page, idéalement après l'introduction "
                 "et en fin de page. Un composant (Symbol) réutilisable évite de le refaire sur chaque article."),
    "cta_hors_contenu": ("mineur", "Réservation seulement dans le menu ou le pied de page",
                         "Ajoute un encart « Mon analyse offerte » dans le corps de l'article : le lecteur qui finit l'article "
                         "doit avoir le bouton sous les yeux."),
    "variante_non_redirigee": ("critique", "Une autre version de l'adresse du site s'affiche sans rediriger",
                               "Site settings > Publishing : coche « Make default » sur le domaine www et active la redirection "
                               "HTTPS (« Enable SSL » + « Redirect to HTTPS »), puis Publish."),
    "redirection_en_chaine": ("mineur", "Redirections en chaîne (plusieurs sauts)",
                              "Site settings > Publishing > 301 Redirects : fais pointer l'ancienne URL directement vers la "
                              "destination finale."),
    "slash_duplique": ("important", "La même page répond avec et sans « / » final (contenu dupliqué)",
                       "Ajoute une redirection 301 de la version avec « / » vers la version sans, ou vérifie que la balise "
                       "canonique pointe vers la version sans « / »."),
    "soft_404": ("important", "Une adresse inexistante répond « 200 » au lieu de « 404 »",
                 "Vérifie que la page 404 de Webflow est bien la page utilitaire « 404 » (Pages > Utility pages) et "
                 "qu'aucune règle de redirection générique (/(.*)) n'envoie tout vers l'accueil."),
    "non_indexee": ("important", "Page saine mais pas dans l'index de Google",
                    "Si Google l'a « explorée mais pas indexée », c'est un signal de qualité : enrichir le contenu ou la "
                    "fusionner (brief possible). Sinon : demande l'indexation dans Search Console > Inspection de l'URL."),
    "canonique_google": ("important", "Google a choisi une autre page comme version principale",
                         "Les deux pages se ressemblent trop pour Google : différencie leur contenu, ou ajoute une "
                         "redirection 301 si l'une est en trop."),
    "image_lourde": ("important", "Images de plus de 300 Ko",
                     "Remplace l'image par une version compressée (WebP, 1600 px de large au plus) : dans Webflow, panneau "
                     "Assets > sélectionne l'image > « Convert to WebP » ou « Compress », puis Publish."),
    "image_format": ("mineur", "Images en JPG/PNG lourdes, convertissables en WebP",
                     "Panneau Assets > sélectionne les images > « Convert to WebP », puis Publish."),
}
PENALTY = {"critique": 12, "important": 4, "mineur": 1}
CAP_PER_CODE = 20


VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
CHROME_TAGS = {"nav", "header", "footer"}
CHROME_ROLES = {"banner", "navigation", "contentinfo"}


def cta_kind(href: str) -> str | None:
    """Lien qui mène à une prise de contact (ce qui fait un rendez-vous)."""
    h = (href or "").lower()
    if "#rdv" in h or "cal.com" in h:
        return "rdv"
    if "wa.me" in h or "whatsapp" in h:
        return "whatsapp"
    if h.startswith("tel:"):
        return "telephone"
    if h.rstrip("/").endswith("/contact") or h.startswith("/contact"):
        return "contact"
    return None


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.meta, self.robots, self.canonical, self.lang = "", None, "", "", ""
        self.og_title = self.og_image = False
        self.h1, self.links, self.imgs_no_alt, self.imgs = 0, [], 0, 0
        self.no_alt_src: list[str] = []
        self.anchors: list[dict] = []      # {"href", "ancre", "zone"}
        self.ctas: list[dict] = []         # {"type", "zone"}
        self.images: list[str] = []
        self.jsonld: list[str] = []
        self.words = 0
        self._in, self._skip = "", 0
        self._buf: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._a: dict | None = None

    @property
    def _zone(self) -> str:
        return "navigation" if any(chrome for _, chrome in self._stack) else "contenu"

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag not in VOID:
            cls = a.get("class", "").lower()
            chrome = (tag in CHROME_TAGS or a.get("role", "").lower() in CHROME_ROLES
                      or "w-nav" in cls.split() or "footer" in cls)
            self._stack.append((tag, chrome))
        if a.get("data-cal-link"):
            self.ctas.append({"type": "rdv", "zone": self._zone})
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in = "title"
        elif tag == "meta":
            name, prop = a.get("name", "").lower(), a.get("property", "").lower()
            if name == "description":
                self.meta = a.get("content", "")
            elif name in ("robots", "googlebot"):
                self.robots += " " + a.get("content", "").lower()
            elif prop == "og:title" and a.get("content"):
                self.og_title = True
            elif prop == "og:image" and a.get("content"):
                self.og_image = True
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href", "")
        elif tag == "h1":
            self.h1 += 1
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
            self._a = {"href": a["href"], "ancre": a.get("aria-label", ""), "zone": self._zone, "_txt": []}
            kind = cta_kind(a["href"])
            if kind:
                self.ctas.append({"type": kind, "zone": self._zone})
        elif tag == "iframe" and "cal.com" in a.get("src", "").lower():
            self.ctas.append({"type": "rdv", "zone": self._zone})
        elif tag == "img":
            self.imgs += 1
            if a.get("src") and not a["src"].startswith("data:"):
                self.images.append(a["src"])
            if "alt" not in a or (not a["alt"].strip() and a.get("role") != "presentation"
                                  and a.get("aria-hidden") != "true"):
                self.imgs_no_alt += 1
                if a.get("src") and not a["src"].startswith("data:"):
                    self.no_alt_src.append(a["src"])
            if self._a is not None and a.get("alt"):
                self._a["_txt"].append(a["alt"])
        elif tag == "script":
            self._skip += 1
            if "cal.com" in a.get("src", "").lower():
                self.ctas.append({"type": "rdv", "zone": self._zone})
            if a.get("type", "").lower() == "application/ld+json":
                self._in = "jsonld"
        elif tag in ("style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title" and self._in == "title":
            self.title = "".join(self._buf).strip()
        elif tag == "script" and self._in == "jsonld":
            self.jsonld.append("".join(self._buf))
        if tag == "a" and self._a is not None:
            txt = " ".join(" ".join(self._a.pop("_txt")).split())
            self._a["ancre"] = (txt or self._a["ancre"])[:120]
            self.anchors.append(self._a)
            self._a = None
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        if tag in ("title", "script"):
            self._in, self._buf = "", []
        if tag not in VOID:
            for i in range(len(self._stack) - 1, -1, -1):
                if self._stack[i][0] == tag:
                    del self._stack[i:]
                    break

    def handle_data(self, data):
        if self._in:
            self._buf.append(data)
        elif not self._skip:
            self.words += len(data.split())
            if self._a is not None:
                self._a["_txt"].append(data)


def _jsonld_types(blocks: list[str]) -> tuple[list[str], bool]:
    types, invalid = [], False
    for raw in blocks:
        try:
            data = json.loads(raw)
        except ValueError:
            invalid = True
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack += node
            elif isinstance(node, dict):
                t = node.get("@type")
                types += t if isinstance(t, list) else ([t] if t else [])
                stack += [v for k, v in node.items() if isinstance(v, (dict, list))]
    return sorted(set(map(str, types))), invalid


def _norm(url: str) -> str:
    url = urldefrag(url)[0]
    p = urlparse(url)
    path = p.path or "/"
    return f"{p.scheme}://{p.netloc.lower()}{path}"


def _same(a: str, b: str) -> bool:
    return _norm(a).rstrip("/") == _norm(b).rstrip("/")


@dataclass
class Crawl:
    pages: dict[str, dict] = field(default_factory=dict)
    issues: list[dict] = field(default_factory=list)
    robots: dict = field(default_factory=dict)


def crawl(site, site_url: str, max_pages: int = MAX_PAGES) -> Crawl:
    """Explore le site depuis l'accueil et le sitemap (liens internes, sans suivre les redirections)."""
    home = _norm(site_url)
    host = urlparse(home).netloc
    sitemap = {_norm(u) for u in site.sitemap_urls()}
    result = Crawl()
    depth = {home: 0}
    inlinks: Counter = Counter()
    queue = deque([home] + sorted(sitemap - {home}))
    for u in sitemap:
        depth.setdefault(u, 99)  # profondeur réelle calculée si on y arrive par un lien
    seen: set[str] = set()
    while queue and len(seen) < max_pages:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        f = site.fetch(url)
        info = {"status": f.status if f else 0, "ms": f.ms if f else None, "dans_sitemap": url in sitemap,
                "profondeur": depth.get(url, 99)}
        if f and 300 <= f.status < 400:
            info["redirige_vers"] = _norm(urljoin(url, f.headers.get("location", "")))
        if f and f.status == 200 and f.html:
            p = _Parser()
            p.feed(f.html)
            types, invalid = _jsonld_types(p.jsonld)
            noindex = "noindex" in p.robots or "noindex" in f.headers.get("x-robots-tag", "").lower()
            info.update(title=p.title, meta=p.meta, h1=p.h1, canonical=p.canonical, noindex=noindex, lang=p.lang,
                        jsonld=types, jsonld_invalide=invalid, mots=p.words, images=p.imgs,
                        images_sans_alt=p.imgs_no_alt, og=p.og_title and p.og_image,
                        og_titre=bool(p.og_title), og_image=bool(p.og_image),
                        cta=sorted({c["type"] for c in p.ctas}),
                        cta_contenu=sorted({c["type"] for c in p.ctas if c["zone"] == "contenu"}),
                        images_src=list(dict.fromkeys(urljoin(url, i) for i in p.images))[:40],
                        images_sans_alt_src=list(dict.fromkeys(urljoin(url, i) for i in p.no_alt_src))[:20])
            ancres = []
            for anc in p.anchors:
                t = urljoin(url, anc["href"])
                if urlparse(t).scheme in ("http", "https") and urlparse(t).netloc.lower() == host and _norm(t) != url:
                    ancres.append({"url": _norm(t), "ancre": anc["ancre"], "zone": anc["zone"]})
            info["ancres"] = ancres[:150]
            for href in p.links:
                target = urljoin(url, href)
                if urlparse(target).scheme not in ("http", "https") or urlparse(target).netloc.lower() != host:
                    continue
                target = _norm(target)
                if target == url or urlparse(target).path.lower().endswith(ASSET_EXT):
                    continue
                inlinks[target] += 1
                info.setdefault("liens", []).append(target)
                if target not in depth or depth[target] > info["profondeur"] + 1:
                    depth[target] = info["profondeur"] + 1
                    if result.pages.get(target):
                        result.pages[target]["profondeur"] = depth[target]
                if target not in seen:
                    queue.append(target)
        result.pages[url] = info
    for url, info in result.pages.items():
        info["liens_entrants"] = inlinks.get(url, 0)
        info["profondeur"] = depth.get(url, 99)
        info["liens"] = sorted(set(info.get("liens", [])))
    result.issues = _issues(result.pages, home) + linking_issues(result.pages, home)
    return result


def check_robots(site, site_url: str) -> tuple[dict, list[dict]]:
    """robots.txt (moteurs et IA de recherche) et refus éventuels du serveur pour les robots d'IA."""
    issues = []
    txt = site.robots_txt() if hasattr(site, "robots_txt") else ""
    rp = RobotFileParser()
    rp.parse(txt.splitlines())
    home = _norm(site_url)
    bloques = [b for b in SEARCH_BOTS if txt and not rp.can_fetch(b, home)]
    for b in bloques:
        issues.append(_issue("robot_bloque", home, f"{b} ({SEARCH_BOTS[b]}) est bloqué dans robots.txt"))
    refuses = []
    if hasattr(site, "fetch"):
        for bot, ua in BOT_UA.items():
            f = site.fetch(home, user_agent=ua)
            if f is not None and f.status in (401, 403, 429, 503):
                refuses.append(bot)
                issues.append(_issue("robot_refuse", home, f"{bot} reçoit une réponse {f.status}"))
    data = {
        "robots_txt": bool(txt), "moteurs_ia_bloques": bloques, "refus_serveur": refuses,
        "entrainement_bloques": [b for b in TRAINING_BOTS if txt and not rp.can_fetch(b, home)],
        "sitemap_declare": "sitemap:" in txt.lower(),
    }
    return data, issues


def _issue(code: str, url: str, detail: str = "") -> dict:
    return {"code": code, "url": url, "gravite": ISSUES[code][0], "detail": detail}


def _issues(pages: dict[str, dict], home: str) -> list[dict]:
    out: list[dict] = []
    ok = {u: p for u, p in pages.items() if p["status"] == 200 and "title" in p}
    indexable = {u: p for u, p in ok.items() if not p["noindex"]
                 and (not p["canonical"] or _same(p["canonical"], u))}
    titles = Counter(p["title"] for p in indexable.values() if p["title"])
    metas = Counter(p["meta"] for p in indexable.values() if p["meta"])
    for url, p in pages.items():
        st = p["status"]
        if st == 0 or st >= 400:
            out.append(_issue("erreur_http", url, f"statut {st or 'injoignable'}"))
            for src, sp in pages.items():
                if url in sp.get("liens", []):
                    out.append(_issue("lien_casse", src, f"lien vers {url} ({st or 'injoignable'})"))
        elif 300 <= st < 400:
            if p["dans_sitemap"]:
                out.append(_issue("sitemap_non_indexable", url, f"redirige vers {p.get('redirige_vers')}"))
            for src, sp in pages.items():
                if url in sp.get("liens", []):
                    out.append(_issue("lien_redirige", src, f"lien vers {url} -> {p.get('redirige_vers')}"))
    for url, p in ok.items():
        utility = any(k in urlparse(url).path.lower() for k in UTILITY_PATHS)
        if p["noindex"]:
            if p["dans_sitemap"]:
                out.append(_issue("noindex", url))
            continue
        if p["canonical"] and not _same(p["canonical"], url):
            out.append(_issue("canonique_autre", url, f"canonique : {p['canonical']}"))
            if p["dans_sitemap"]:
                out.append(_issue("sitemap_non_indexable", url, "canonique vers une autre URL"))
            continue
        if not p["dans_sitemap"]:
            out.append(_issue("hors_sitemap", url))
        if not p["title"]:
            out.append(_issue("title_absent", url))
        elif len(p["title"]) > TITLE_MAX:
            out.append(_issue("title_trop_long", url, f"{len(p['title'])} caractères"))
        if p["title"] and titles[p["title"]] > 1:
            out.append(_issue("title_duplique", url, p["title"]))
        if not utility:
            if not p["meta"]:
                out.append(_issue("meta_absente", url))
            elif len(p["meta"]) > META_MAX:
                out.append(_issue("meta_trop_longue", url, f"{len(p['meta'])} caractères"))
            if p["meta"] and metas[p["meta"]] > 1:
                out.append(_issue("meta_dupliquee", url))
            if p["mots"] < THIN_WORDS:
                out.append(_issue("contenu_pauvre", url, f"{p['mots']} mots"))
            if not p["jsonld"] and not p["jsonld_invalide"]:
                out.append(_issue("jsonld_absent", url))
        if p["jsonld_invalide"]:
            out.append(_issue("jsonld_invalide", url))
        if p["h1"] == 0:
            out.append(_issue("h1_absent", url))
        elif p["h1"] > 1:
            out.append(_issue("h1_multiple", url, f"{p['h1']} H1"))
        if p["images_sans_alt"]:
            out.append(_issue("alt_manquant", url, f"{p['images_sans_alt']} image(s) sur {p['images']}")
                       | {"srcs": p.get("images_sans_alt_src", [])})
        if not p["lang"].lower().startswith("fr"):
            out.append(_issue("lang_absent", url, p["lang"] or "absent"))
        if url != home and p["liens_entrants"] == 0:
            out.append(_issue("orpheline", url))
        elif 3 < p["profondeur"] < 99:
            out.append(_issue("profondeur", url, f"{p['profondeur']} clics"))
        if not p["og"] and not utility:
            out.append(_issue("og_absent", url))
        if p["ms"] and p["ms"] > 1500:
            out.append(_issue("lente", url, f"{p['ms']} ms"))
    return out


def score(issues: list[dict]) -> int:
    per_code: Counter = Counter()
    for i in issues:
        per_code[i["code"]] += PENALTY[i["gravite"]]
    return max(0, 100 - sum(min(v, CAP_PER_CODE) for v in per_code.values()))


def issue_key(i: dict) -> str:
    return f"{i['code']}|{i['url']}"


def diff(old: dict | None, new: dict) -> dict:
    """Régressions (nouveaux problèmes sérieux), problèmes résolus et changements notables par page."""
    if not old:
        return {"premier_controle": True, "regressions": [], "resolus": [], "changements": [], "nouvelles_pages": []}
    old_keys = {issue_key(i) for i in old.get("issues", [])}
    new_keys = {issue_key(i) for i in new["issues"]}
    changes = []
    for url, p in new["pages"].items():
        o = old.get("pages", {}).get(url)
        if not o:
            continue
        for k, label in (("status", "statut"), ("noindex", "noindex"), ("canonical", "canonique"), ("title", "title"),
                         ("meta", "meta description")):
            if o.get(k) != p.get(k) and (o.get(k) or p.get(k)):
                fmt = (lambda v: "oui" if v else "non") if k == "noindex" else (lambda v: v)
                changes.append({"url": url, "champ": label, "avant": fmt(o.get(k)), "apres": fmt(p.get(k))})
        if o.get("mots") and p.get("mots") and abs(p["mots"] - o["mots"]) > max(80, 0.15 * o["mots"]):
            changes.append({"url": url, "champ": "contenu", "avant": f"{o['mots']} mots", "apres": f"{p['mots']} mots"})
    regressions = [i for i in new["issues"] if issue_key(i) not in old_keys and i["gravite"] != "mineur"]
    broken = {i["url"] for i in regressions}  # une page cassée n'a pas « résolu » ses petits problèmes
    return {
        "premier_controle": False,
        "regressions": regressions,
        "resolus": [i for i in old.get("issues", []) if issue_key(i) not in new_keys and i["url"] not in broken],
        "changements": changes[:40],
        "nouvelles_pages": sorted(u for u, p in new["pages"].items()
                                  if u not in old.get("pages", {}) and p.get("status") == 200),
    }


def grouped(issues: list[dict]) -> list[dict]:
    """Un groupe par type de problème, du plus grave au moins grave."""
    groups: dict[str, dict] = {}
    for i in issues:
        g = groups.setdefault(i["code"], {"code": i["code"], "gravite": i["gravite"], "probleme": ISSUES[i["code"]][1],
                                          "etapes_webflow": ISSUES[i["code"]][2], "pages": []})
        g["pages"].append({"url": i["url"], "detail": i.get("detail", "")} | ({"srcs": i["srcs"]} if i.get("srcs") else {})
                          | ({"images": i["images"]} if i.get("images") else {}))
    order = {"critique": 0, "important": 1, "mineur": 2}
    return sorted(groups.values(), key=lambda g: (order[g["gravite"]], -len(g["pages"])))


def summary(snapshot: dict | None, for_agent: bool = True) -> dict:
    """Ce que voient le Director et l'Analyst : score, évolution, problèmes groupés (5 URL max par type)."""
    if not snapshot:
        return {"disponible": False}
    pages = snapshot["pages"]
    ok = [p for p in pages.values() if p.get("status") == 200 and "title" in p]
    groups = grouped(snapshot["issues"])
    if for_agent:
        groups = [g | {"pages": g["pages"][:5], "nb_pages": len(g["pages"])} for g in groups]
        for g in groups:
            g.pop("etapes_webflow", None)
    return {
        "disponible": True, "jour": snapshot["jour"], "score_sante": snapshot["score"],
        "score_precedent": snapshot.get("score_precedent"),
        "pages_explorees": len(pages), "pages_indexables": sum(1 for p in ok if not p.get("noindex")),
        "pages_avec_jsonld": sum(1 for p in ok if p.get("jsonld")),
        "robots": snapshot.get("robots", {}),
        "evolution": {k: (v[:10] if isinstance(v, list) else v) for k, v in snapshot.get("diff", {}).items()},
        "problemes": groups,
        "hygiene_adresses": snapshot.get("hygiene"),
        "maillage_vers_pages_qui_vendent": _maillage_brief(snapshot.get("maillage"), for_agent),
        "pages_sans_reservation": [u for u, p in ok_pages(pages) if not p.get("cta")],
        **{k: v for k, v in (snapshot.get("hebdo") or {}).items()},
    }


def ok_pages(pages: dict) -> list[tuple[str, dict]]:
    return [(u, p) for u, p in pages.items() if p.get("status") == 200 and "title" in p and not p.get("noindex")
            and not any(k in urlparse(u).path.lower() for k in UTILITY_PATHS)]


def _maillage_brief(m: dict | None, for_agent: bool) -> dict | None:
    if not m:
        return None
    if not for_agent:
        return m
    return {u: {"pages_qui_y_menent_dans_le_texte": v["pages_qui_y_menent_dans_le_texte"], "ancres": v["ancres"],
                "nb_articles_sans_lien": len(v["articles_sans_lien"])} for u, v in m["par_page"].items()}


# ---- Pages qui vendent et maillage interne -----------------------------------------------

def money_pages(pages: dict[str, dict], home: str) -> list[str]:
    """Pages qui amènent des rendez-vous : accueil, étude(s) de cas, contact."""
    out = [home]
    for u in pages:
        path = urlparse(u).path.lower()
        if u != home and ("etude-de-cas" in path or path.rstrip("/").endswith("/contact")):
            out.append(u)
    return [u for u in out if pages.get(u, {}).get("status") == 200]


def is_article(url: str) -> bool:
    path = urlparse(url).path.strip("/")
    return path.startswith("blog/") and path != "blog"


def maillage(pages: dict[str, dict], home: str) -> dict:
    """Liens du texte (hors menu et pied de page) vers les pages qui vendent, et leurs ancres."""
    money = money_pages(pages, home)
    stats = {}
    for m in money:
        sources: dict[str, list[str]] = {}
        for src, p in pages.items():
            for a in p.get("ancres", []):
                if a["url"] == m and a["zone"] == "contenu":
                    sources.setdefault(src, []).append(a["ancre"])
        ancres = Counter(x.strip().lower() for v in sources.values() for x in v if x.strip())
        stats[m] = {"pages_qui_y_menent_dans_le_texte": len(sources), "ancres": dict(ancres.most_common(6)),
                    "articles_sans_lien": sorted(u for u, p in pages.items() if is_article(u)
                                                 and p.get("status") == 200 and not p.get("noindex") and u not in sources)}
    return {"pages_qui_vendent": money, "par_page": stats}


def linking_issues(pages: dict[str, dict], home: str) -> list[dict]:
    money = set(money_pages(pages, home))
    out = []
    for url, p in pages.items():
        if p.get("status") != 200 or "title" not in p or p.get("noindex"):
            continue
        utility = any(k in urlparse(url).path.lower() for k in UTILITY_PATHS)
        if is_article(url) and not any(a["url"] in money and a["zone"] == "contenu" for a in p.get("ancres", [])):
            out.append(_issue("sans_lien_offre", url))
        if utility or url in money and url != home:
            continue
        if not p.get("cta"):
            out.append(_issue("sans_cta", url))
        elif is_article(url) and not p.get("cta_contenu"):
            out.append(_issue("cta_hors_contenu", url, "réservation seulement dans le menu / pied de page"))
    return out


# ---- Hygiène des adresses ------------------------------------------------------------------

def _hops(site, url: str, max_hops: int = 5) -> tuple[int, int, str]:
    """Suit les redirections : (nombre de sauts, statut final, URL finale)."""
    hops = 0
    while hops <= max_hops:
        f = site.fetch(url)
        if f is None:
            return hops, 0, url
        if 300 <= f.status < 400 and f.headers.get("location"):
            url = urljoin(url, f.headers["location"])
            hops += 1
            continue
        return hops, f.status, url
    return hops, 0, url


def check_hygiene(site, site_url: str, pages: dict[str, dict]) -> tuple[dict, list[dict]]:
    """http/https, www/sans www, « / » final, vraie erreur 404, chaînes de redirection."""
    if not hasattr(site, "fetch"):
        return {}, []
    home = _norm(site_url)
    pr = urlparse(home)
    host = pr.netloc
    bare = host[4:] if host.startswith("www.") else "www." + host
    issues, checked = [], []
    for variant in (f"http://{host}/", f"https://{bare}/", f"http://{bare}/"):
        hops, status, final = _hops(site, variant)
        ok = hops > 0 and status == 200 and _same(final, home)
        checked.append({"adresse": variant, "sauts": hops, "arrivee": final if status else "injoignable", "ok": ok})
        if status == 200 and not ok:
            issues.append(_issue("variante_non_redirigee", variant, f"répond 200 sur {final} au lieu de rediriger"))
        elif ok and hops > 1:
            issues.append(_issue("redirection_en_chaine", variant, f"{hops} sauts avant {final}"))
    for url, p in pages.items():
        if p.get("status") in (301, 302, 307, 308):
            hops, status, final = _hops(site, url)
            if hops > 1:
                issues.append(_issue("redirection_en_chaine", url, f"{hops} sauts avant {final}"))
    sample = next((u for u, p in pages.items() if is_article(u) and p.get("status") == 200), None)
    if sample:
        f = site.fetch(sample.rstrip("/") + "/")
        if f is not None and f.status == 200 and f.html:
            pp = _Parser()
            pp.feed(f.html)
            canon = _norm(pp.canonical) if pp.canonical else ""
            if not (canon and canon.rstrip("/") == _norm(sample).rstrip("/") and not canon.endswith("/")):
                issues.append(_issue("slash_duplique", sample.rstrip("/") + "/",
                                     "répond 200 sans canonique vers la version sans /"))
    f = site.fetch(home + "page-inexistante-controle-seo-scale")
    soft = f is not None and f.status == 200
    if soft:
        issues.append(_issue("soft_404", home + "page-inexistante-controle-seo-scale", "statut 200"))
    return {"variantes": checked, "vrai_404": not soft}, issues


# ---- Images -----------------------------------------------------------------------------------

IMG_HEAVY, IMG_FORMAT = 300_000, 100_000


def check_images(site, pages: dict[str, dict], max_images: int = 150) -> tuple[dict, list[dict]]:
    """Poids et format des images (requêtes HEAD, une fois par semaine)."""
    if not hasattr(site, "head"):
        return {}, []
    by_img: dict[str, list[str]] = {}
    for url, p in pages.items():
        if p.get("status") == 200 and not p.get("noindex"):
            for src in p.get("images_src", []):
                by_img.setdefault(src, []).append(url)
    sizes = {}
    for src in list(by_img)[:max_images]:
        h = site.head(src)
        if h and h.get("content-length", "").isdigit():
            sizes[src] = (int(h["content-length"]), h.get("content-type", ""))
    issues = []
    heavy: dict[str, list[str]] = {}
    oldfmt: dict[str, list[str]] = {}
    srcs: dict[tuple[str, str], list[dict]] = {}
    for src, (size, ctype) in sizes.items():
        name = src.rsplit("/", 1)[-1][:60]
        for page in by_img[src]:
            img = {"src": src, "ko": size // 1000, "type": ctype}
            if size > IMG_HEAVY:
                heavy.setdefault(page, []).append(f"{name} ({size // 1000} Ko)")
                srcs.setdefault(("image_lourde", page), []).append(img)
            elif size > IMG_FORMAT and ("jpeg" in ctype or "png" in ctype or src.lower().endswith((".jpg", ".jpeg", ".png"))):
                oldfmt.setdefault(page, []).append(f"{name} ({size // 1000} Ko)")
                srcs.setdefault(("image_format", page), []).append(img)
    for page, lst in heavy.items():
        issues.append(_issue("image_lourde", page, ", ".join(lst[:4])) | {"images": srcs[("image_lourde", page)]})
    for page, lst in oldfmt.items():
        issues.append(_issue("image_format", page, ", ".join(lst[:4])) | {"images": srcs[("image_format", page)]})
    total = sum(v[0] for v in sizes.values())
    return {"images_mesurees": len(sizes), "poids_total_ko": total // 1000,
            "plus_lourdes": [{"image": k.rsplit("/", 1)[-1][:60], "ko": v[0] // 1000}
                             for k, v in sorted(sizes.items(), key=lambda x: -x[1][0])[:5]]}, issues

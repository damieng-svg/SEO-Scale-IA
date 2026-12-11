"""Technical SEO : contrôle technique quotidien (sans IA), corrections avec la marche à suivre dans Webflow
et revérification, données structurées pour les IA, vitesse, et titles / metas écrits en regardant Google."""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urljoin, urlparse

from .. import tech_crawl
from ..analysis import expected_ctr, normalize
from ..db import APPLIED, APPROVED, PENDING, REVISION, SUPERSEDED
from ..profile import get_profile, profile_block
from ..sources.gsc import inspect_urls, period
from .base import Context
from .legal_reviewer import review
from .schemas import AltTexts, LinkPlan, MetaChoices, SchemaProposal
from .tools import strict_schema, tool

AGENT = "technical_seo"
TITLE_MAX, META_MAX = 60, 155
WEEKLY_KEY = "tech_weekly_day"
BING_DAILY_MAX = 10
SPEED_PAGES = 5
MAX_INSPECTIONS = 60
NO_FIX_CARD = ("jsonld_absent",)  # traité par une proposition de balisage, pas par une carte de correction
FORBIDDEN_SCHEMA_KEYS = ("aggregateRating", "review", "reviewRating")


# ---- Contrôle technique ---------------------------------------------------------------

def _weekly_due(ctx: Context) -> bool:
    last = ctx.db.get_kv(WEEKLY_KEY)
    return not last or date.fromisoformat(last) <= ctx.today - timedelta(days=7)


def latest(db) -> dict | None:
    raw = db.get_kv(tech_crawl.SNAPSHOT_KEY)
    return json.loads(raw) if raw else None


def _speed(ctx: Context, snapshot_pages: dict) -> tuple[dict | None, list[dict]]:
    """PageSpeed sur l'accueil et les pages qui ont le plus d'impressions Google."""
    home = tech_crawl._norm(ctx.settings.site_url)
    urls = [home]
    if ctx.gsc is not None:
        start, end = period(28, today=ctx.today)
        for r in sorted(ctx.gsc.query(start, end, ["page"], 100), key=lambda r: -r.impressions):
            u = tech_crawl._norm(r.keys[0])
            if u not in urls and snapshot_pages.get(u, {}).get("status") == 200:
                urls.append(u)
    results = ctx.pagespeed.run_many(urls[:SPEED_PAGES])
    issues = []
    for r in results:
        if r.get("erreur"):
            continue
        field = r.get("terrain_page") or {}
        if field.get("global") == "mauvais":
            issues.append(tech_crawl._issue("vitesse_mauvaise", r["url"], "données réelles Chrome : mauvais"))
        elif r.get("score_mobile") is not None and r["score_mobile"] < 50:
            issues.append(tech_crawl._issue("vitesse_mauvaise", r["url"], f"score mobile {r['score_mobile']}/100"))
        elif r.get("score_mobile") is not None and r["score_mobile"] < 80:
            issues.append(tech_crawl._issue("vitesse_moyenne", r["url"], f"score mobile {r['score_mobile']}/100"))
    return {"jour": ctx.today.isoformat(), "pages": results}, issues  # noqa


def _index_check(ctx: Context, pages: dict) -> tuple[dict | None, list[dict]]:
    """Inspection d'URL Google de toutes les pages indexables : sont-elles vraiment dans l'index ?"""
    if getattr(ctx.gsc, "service", None) is None:
        return None, []
    urls = [u for u, p in pages.items() if p.get("status") == 200 and "title" in p and not p.get("noindex")
            and (not p.get("canonical") or tech_crawl._same(p["canonical"], u))][:MAX_INSPECTIONS]
    results = inspect_urls(ctx.gsc, ctx.settings.gsc_property, urls)
    issues = []
    for r in results:
        if r.get("erreur"):
            continue
        if r.get("verdict") != "PASS":
            issues.append(tech_crawl._issue("non_indexee", r["url"], r.get("couverture") or r.get("verdict") or ""))
        elif r.get("canonique_google") and not tech_crawl._same(r["canonique_google"], r["url"]):
            issues.append(tech_crawl._issue("canonique_google", r["url"], f"Google a retenu {r['canonique_google']}"))
    return {"pages_controlees": len(results), "dans_l_index": sum(r.get("verdict") == "PASS" for r in results),
            "erreurs": sum(1 for r in results if r.get("erreur"))}, issues


def _site_metrics(reader, url: str) -> dict:
    """Ce qu'on compare avec les concurrents : contenu de l'accueil, données structurées, taille du site."""
    out: dict = {"site": url}
    f = reader.fetch(url) if hasattr(reader, "fetch") else None
    if f is not None and 300 <= f.status < 400:
        url = urljoin(url, f.headers.get("location", ""))
        f = reader.fetch(url)
    if f is None or f.status != 200 or not f.html:
        return out | {"erreur": f"accueil injoignable ({f.status if f else 'pas de réponse'})"}
    p = tech_crawl._Parser()
    p.feed(f.html)
    types, _ = tech_crawl._jsonld_types(p.jsonld)
    locs = reader.sitemap_urls()
    subs = [u for u in locs if u.lower().endswith(".xml")]
    if subs and hasattr(reader, "sitemap_urls_from"):  # index de sitemaps (WordPress…)
        pages = [u for u in locs if not u.lower().endswith(".xml")]
        for sub in subs[:5]:
            pages += reader.sitemap_urls_from(sub)
        locs = pages
    return out | {
        "title": p.title, "mots_accueil": p.words, "donnees_structurees": types,
        "pages_dans_le_sitemap": len(locs), "articles": sum(1 for u in locs if "/blog" in u or "/article" in u),
        "reservation_visible": bool(p.ctas),
    }


def _competitors(ctx: Context) -> dict | None:
    sites = get_profile(ctx.db).get("sites_concurrents") or []
    if not sites or not hasattr(ctx.site, "for_site"):
        return None
    rows = [_site_metrics(ctx.site, tech_crawl._norm(ctx.settings.site_url)) | {"nous": True}]
    for u in sites[:6]:
        try:
            rows.append(_site_metrics(ctx.site.for_site(u), u))
        except Exception as exc:
            rows.append({"site": u, "erreur": str(exc)[:150]})
    if ctx.pagespeed is not None:
        scores = {r["url"]: r.get("score_mobile") for r in ctx.pagespeed.run_many([r["site"] for r in rows])}
        for r in rows:
            r["score_mobile"] = scores.get(r["site"])
    return {"jour": ctx.today.isoformat(), "sites": rows}


def daily_check(ctx: Context) -> list[str]:
    """Chaque jour : explore le site, adresses et robots, compare avec la veille, revérifie les corrections,
    alerte en cas de régression. Une fois par semaine : vitesse, index Google, images, concurrents, et une
    proposition de données structurées et de liens internes."""
    if not hasattr(ctx.site, "fetch"):
        return []
    done: list[str] = []
    old = latest(ctx.db)
    c = tech_crawl.crawl(ctx.site, ctx.settings.site_url)
    robots, robot_issues = tech_crawl.check_robots(ctx.site, ctx.settings.site_url)
    hygiene, hygiene_issues = tech_crawl.check_hygiene(ctx.site, ctx.settings.site_url, c.pages)
    issues = c.issues + robot_issues + hygiene_issues
    weekly = _weekly_due(ctx)
    hebdo = dict((old or {}).get("hebdo") or {})
    hebdo_issues: dict = dict((old or {}).get("hebdo_issues") or {})
    if weekly:
        checks = (
            ("vitesse", lambda: _speed(ctx, c.pages) if ctx.pagespeed is not None else (None, [])),
            ("index_google", lambda: _index_check(ctx, c.pages)),
            ("images", lambda: tech_crawl.check_images(ctx.site, c.pages)),
            ("concurrents", lambda: (_competitors(ctx), [])),
        )
        for name, fn in checks:
            try:
                data, found = fn()
            except Exception as exc:
                ctx.log(f"Technical SEO : {name} en erreur ({exc})")
                continue
            if data:
                hebdo[name], hebdo_issues[name] = data, found
                done.append({"vitesse": "Vitesse mesurée (PageSpeed)", "index_google": "Index Google vérifié page par page",
                             "images": "Poids des images contrôlé", "concurrents": "Comparaison technique avec les concurrents"}[name])
    issues += [i for lst in hebdo_issues.values() for i in lst]
    snap = {"jour": ctx.today.isoformat(), "pages": c.pages, "issues": issues, "robots": robots, "hygiene": hygiene,
            "maillage": tech_crawl.maillage(c.pages, tech_crawl._norm(ctx.settings.site_url)),
            "score": tech_crawl.score(issues), "score_precedent": (old or {}).get("score"),
            "hebdo": hebdo, "hebdo_issues": hebdo_issues}
    snap["diff"] = tech_crawl.diff(old, snap)
    if old:
        ctx.db.set_kv(tech_crawl.PREVIOUS_KEY, json.dumps(old, ensure_ascii=False))
    ctx.db.set_kv(tech_crawl.SNAPSHOT_KEY, json.dumps(snap, ensure_ascii=False))
    done.append(f"Contrôle technique : {len(c.pages)} pages, santé {snap['score']}/100")

    verified = _verify_fixes(ctx, snap)
    if verified:
        done.append(f"{verified} correction(s) technique(s) revérifiée(s)")
    urgent = [i for i in issues if i["gravite"] == "critique"] + snap["diff"]["regressions"]
    cards = fix_cards(ctx, urgent)
    if cards:
        done.append(f"{len(cards)} correction(s) urgente(s) proposée(s)")
    from . import tech_api

    if tech_api.propose(ctx, snap):
        done.append("Corrections techniques automatiques proposées (balises, textes alternatifs)")
    sent = _submit_to_bing(ctx, snap)
    if sent:
        done.append(f"{sent} page(s) soumise(s) à Bing")
    if weekly:
        ctx.db.set_kv(WEEKLY_KEY, ctx.today.isoformat())
        target = _schema_target(ctx, snap)
        if target and propose_schema(ctx, target):
            done.append("Données structurées proposées pour " + (urlparse(target).path or "/"))
        if propose_links(ctx, snap):
            done.append("Liens internes proposés vers une page qui vend")
    return done


def _open_card(ctx: Context, key: str) -> dict | None:
    for p in ctx.db.list_proposals(status=[PENDING, APPROVED, REVISION], kind="tech_fix", limit=200):
        if p.get("dedup_key") == key:
            return p
    return None


def _recently_rejected(ctx: Context, key: str) -> bool:
    since = (ctx.today - timedelta(days=30)).isoformat()
    return any(p.get("dedup_key") == key and (p.get("decided_at") or p["created_at"]) >= since
               for p in ctx.db.list_proposals(status="rejected", kind="tech_fix", limit=100))


VISION_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def alt_suggestions(ctx: Context, pages: list[dict], max_images: int = 12, feedback: str = "") -> list[dict]:
    """Propose un texte alternatif pour chaque image qui n'en a pas (un appel léger, l'IA voit les images)."""
    seen: dict[str, str] = {}
    for pg in pages:
        for src in pg.get("srcs", []):
            seen.setdefault(src, pg["url"])
    srcs = list(seen)[:max_images]
    if not srcs:
        return []
    images = [("url", u) for u in srcs if urlparse(u).path.lower().endswith(VISION_EXT)]
    prompt = (
        "Rédige le texte alternatif (attribut alt) de chaque image ci-dessous, pour le site d'une agence SEO "
        "réservée aux avocats. Décris ce que montre l'image et pourquoi elle est là, sans bourrage de mots-clés, "
        "sans « image de ». Marque decorative=true pour les fonds, motifs, icônes de décoration.\n"
        "Les images jointes sont dans le même ordre que la liste (les SVG ne sont pas joints : déduis-les du nom "
        "de fichier et de la page).\n\n"
        + "\n".join(f"- {u} (page {seen[u]})" for u in srcs)
        + (f"\n\nRetour de Damien sur ta proposition précédente, à appliquer : {feedback}" if feedback else ""))
    try:
        out = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=AltTexts, effort="low",
                                 max_tokens=3000, images=images or None)
    except Exception as exc:  # une image illisible pour l'IA (format, CDN) ne doit pas tout bloquer
        if not images:
            raise
        ctx.log(f"Technical SEO : images non lues ({str(exc)[:120]}), alt déduits des noms de fichier")
        out = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt.replace(
            "Les images jointes sont dans le même ordre que la liste", "Les images ne sont pas jointes"),
            schema=AltTexts, effort="low", max_tokens=3000)
    by_src = {a.src: a for a in out.images}
    return [{"src": u, "page": seen[u], "alt": (by_src[u].alt.strip() if u in by_src else ""),
             "decorative": bool(by_src[u].decorative) if u in by_src else False} for u in srcs]


def fix_cards(ctx: Context, issues: list[dict], mission: dict | None = None, force: bool = False) -> list[int]:
    """Une carte par type de problème (toutes les pages concernées), avec la marche à suivre dans Webflow.
    force=True : demandé par Damien (bouton de l'agent Webflow) → ni filtre API, ni refus récent."""
    from . import tech_api

    created = []
    snap = latest(ctx.db) if ctx.settings.webflow_enabled and not force else None
    if not force:
        issues = [i for i in issues if not tech_api.handled_by_api(ctx, i, snap)]
    for g in tech_crawl.grouped([i for i in issues if i["code"] not in NO_FIX_CARD]):
        key = f"tech:{g['code']}"
        existing = _open_card(ctx, key)
        if existing:
            if existing["status"] == PENDING:
                known = {pg["url"] for pg in existing["payload"].get("pages", [])}
                extra = [pg for pg in g["pages"] if pg["url"] not in known]
                if extra:
                    ctx.db.update_payload(existing["id"], existing["payload"] | {
                        "pages": existing["payload"].get("pages", []) + extra})
                if g["code"] == "alt_manquant" and ctx.settings.webflow_enabled and not existing["payload"].get("alts"):
                    alts = alt_suggestions(ctx, g["pages"])
                    if alts:
                        ctx.db.update_payload(existing["id"], ctx.db.get_proposal(existing["id"])["payload"] | {"alts": alts})
            continue
        if not force and _recently_rejected(ctx, key):
            continue
        n = len(g["pages"])
        # force (bouton de l'agent) : les alt sont rédigés ensuite par l'agent, en arrière-plan, pas pendant le clic
        alts = (alt_suggestions(ctx, g["pages"]) if g["code"] == "alt_manquant" and ctx.settings.webflow_enabled
                and not force else [])
        pid = ctx.db.add_proposal(
            agent=AGENT, kind="tech_fix", run_id=ctx.run_id, dedup_key=key,
            title=f"[{g['gravite']}] {g['probleme']}" + (f" ({n} pages)" if n > 1 else ""),
            summary=", ".join(urlparse(pg["url"]).path or "/" for pg in g["pages"][:4]) + (" …" if n > 4 else ""),
            payload={"code": g["code"], "gravite": g["gravite"], "probleme": g["probleme"],
                     "etapes": g["etapes_webflow"], "pages": g["pages"]} | ({"mission": mission} if mission else {})
                    | ({"alts": alts} if alts else {}),
        )
        ctx.log(f"Technical SEO : correction #{pid} ({g['code']}, {n} page(s))")
        created.append(pid)
    return created


def _verify_fixes(ctx: Context, snap: dict) -> int:
    """Après « C'est fait » (ou même sans), regarde si le problème a disparu au contrôle du jour."""
    current = {(i["code"], i["url"]) for i in snap["issues"]}
    jsonld = {u: p.get("jsonld") for u, p in snap["pages"].items()}
    day = ctx.today.strftime("%d/%m")
    n = 0
    since = (ctx.today - timedelta(days=45)).isoformat()
    from ..publisher import pending_publish

    unpublished = {i["id"] for i in pending_publish(ctx.db)}  # écrit dans Webflow mais pas encore en ligne
    for p in ctx.db.list_proposals(status=[PENDING, APPROVED, APPLIED], limit=300):
        if p["id"] in unpublished:
            continue
        d = p["payload"]
        if p["kind"] == "tech_fix" and d.get("code"):
            if p["status"] == APPLIED and (d.get("verifie") or p["created_at"] < since):
                continue
            remaining = [pg for pg in d.get("pages", []) if (d["code"], pg["url"]) in current]
        elif p["kind"] == "internal_links" and p["status"] == APPLIED and not d.get("verifie") \
                and p["created_at"] >= since:
            remaining = [sg for sg in d.get("suggestions", []) if not any(
                a["url"] == d["cible"] and a["zone"] == "contenu"
                for a in snap["pages"].get(sg["page_source"], {}).get("ancres", []))]
        elif p["kind"] == "schema_markup" and p["status"] in (APPROVED, APPLIED) and not d.get("verifie"):
            types = jsonld.get(tech_crawl._norm(d.get("url", "")))
            remaining = [] if types else [{"url": d.get("url")}]
            if remaining and p["status"] == APPROVED:
                continue  # pas encore collé : on attend « C'est fait »
        else:
            continue
        if not remaining:
            n += 1
            if p["status"] == PENDING:
                ctx.db.set_status(p["id"], SUPERSEDED, apply_result=f"Problème disparu au contrôle du {day}.")
            else:
                ctx.db.update_payload(p["id"], d | {"verifie": ctx.today.isoformat()})
                ctx.db.set_status(p["id"], APPLIED, applied_at=p.get("applied_at") or ctx.today.isoformat(),
                                  apply_result=f"Vérifié corrigé au contrôle du {day} ✓")
        elif p["status"] == APPLIED:
            n += 1
            ctx.db.update_payload(p["id"], d | ({"pages": remaining} if p["kind"] == "tech_fix" else
                                                ({"suggestions": remaining} if p["kind"] == "internal_links" else {})))
            ctx.db.set_status(p["id"], APPROVED, apply_result=(
                f"Encore présent sur {len(remaining)} page(s) au contrôle du {day} : à reprendre "
                "(pense à publier le site dans Webflow)."))
    return n


def _submit_to_bing(ctx: Context, snap: dict) -> int:
    """Nouvelles pages et pages modifiées soumises à Bing (qui alimente la recherche de ChatGPT et Copilot)."""
    if ctx.bing is None or not hasattr(ctx.bing, "submit_urls"):
        return 0
    d = snap["diff"]
    if d.get("premier_controle"):
        urls = [u for u, p in snap["pages"].items() if p.get("dans_sitemap") and p.get("status") == 200]
    else:
        urls = d["nouvelles_pages"] + [c["url"] for c in d["changements"] if c["champ"] in ("title", "meta description", "contenu")]
    urls = [u for u in dict.fromkeys(urls) if snap["pages"].get(u, {}).get("status") == 200
            and not snap["pages"][u].get("noindex")][:BING_DAILY_MAX]
    if not urls:
        return 0
    try:
        return ctx.bing.submit_urls(urls)
    except Exception as exc:
        ctx.log(f"Technical SEO : soumission Bing en erreur ({exc})")
        return 0


# ---- Données structurées (lisibilité par Google et les IA) -----------------------------

def _schema_target(ctx: Context, snap: dict) -> str | None:
    """Page prioritaire sans JSON-LD : accueil, puis étude de cas, puis pages avec le plus d'impressions."""
    candidates = [u for u, p in snap["pages"].items() if p.get("status") == 200 and "title" in p
                  and not p.get("noindex") and not p.get("jsonld")
                  and not any(k in urlparse(u).path.lower() for k in tech_crawl.UTILITY_PATHS)]
    if not candidates:
        return None
    home = tech_crawl._norm(ctx.settings.site_url)
    imps: dict[str, float] = {}
    if ctx.gsc is not None:
        start, end = period(28, today=ctx.today)
        imps = {tech_crawl._norm(r.keys[0]): r.impressions for r in ctx.gsc.query(start, end, ["page"], 200)}
    candidates.sort(key=lambda u: (u != home, "etude-de-cas" not in u, -imps.get(u, 0)))
    for u in candidates:
        if not ctx.db.has_open_dedup(f"schema:{urlparse(u).path or '/'}"):
            return u
    return None


def _strip_forbidden(node):
    if isinstance(node, dict):
        return {k: _strip_forbidden(v) for k, v in node.items() if k not in FORBIDDEN_SCHEMA_KEYS}
    if isinstance(node, list):
        return [_strip_forbidden(x) for x in node]
    return node


def _faq_questions(node) -> list[str]:
    out = []
    if isinstance(node, list):
        for x in node:
            out += _faq_questions(x)
    elif isinstance(node, dict):
        if node.get("@type") == "Question" and isinstance(node.get("name"), str):
            out.append(node["name"])
        for v in node.values():
            if isinstance(v, (dict, list)):
                out += _faq_questions(v)
    return out


def propose_schema(ctx: Context, url: str, mission: dict | None = None, replace_invalid: bool = False) -> int | None:
    path = urlparse(url).path or "/"
    key = f"schema:{path}"
    if ctx.db.has_open_dedup(key):
        return None
    info = ctx.site.page(url)
    if info is None:
        return None
    prompt = (
        f"Page : {url}\nTitle : {info.title}\nMeta : {info.meta_description}\nH1 : {info.h1}\n"
        f"Intertitres : {json.dumps(info.headings, ensure_ascii=False)}\n\nTexte visible (extrait) :\n{info.text[:6000]}\n\n"
        f"Fiche de l'agence :\n{profile_block(get_profile(ctx.db))}\n\n"
        "Rédige le balisage JSON-LD de cette page (schema.org) pour que Google et les IA comprennent qui est "
        "SEO Scale, ce que la page propose et qui l'a écrite."
        + (" La page contient aujourd'hui un bloc JSON-LD illisible (JSON invalide) : le tien le remplacera."
           if replace_invalid else "")
        + (f"\n\nMission du SEO Director : {mission.get('consigne', '')}" if mission else "")
    )
    proposal = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=SchemaProposal,
                                  effort="medium", max_tokens=8000)
    warnings = list(proposal.a_verifier)
    try:
        data = json.loads(proposal.jsonld)
    except ValueError:
        ctx.log(f"Technical SEO : JSON-LD invalide pour {path}, proposition abandonnée.")
        return None
    cleaned = _strip_forbidden(data)
    if cleaned != data:
        warnings.append("Avis et notes retirés : pas de note affichée sans avis clients réels et vérifiables.")
    text = normalize(info.text)
    if any(normalize(q)[:40] not in text for q in _faq_questions(cleaned)):
        warnings.append("La FAQ balisée doit reprendre mot pour mot des questions visibles sur la page.")
    code = json.dumps(cleaned, ensure_ascii=False, indent=2)
    payload = {
        "url": url, "types": proposal.types, "jsonld": code, "explication": proposal.explication,
        "a_verifier": warnings,
        "etapes": ("Webflow > Pages > roue de la page > Custom code > « Inside <head> tag » : colle le bloc "
                   "ci-dessous (avec les balises <script>), Save, puis Publish. Je vérifie au contrôle suivant "
                   "que Google peut le lire."),
    } | ({"mission": mission} if mission else {}) | ({"remplace_invalide": True} if replace_invalid else {})
    compliance = review(ctx, "données structurées JSON-LD (informations sur l'agence affichées par Google)", payload)
    label = "la page d'accueil" if path == "/" else path
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="schema_markup", run_id=ctx.run_id, dedup_key=key,
        title=(f"Données structurées illisibles à remplacer sur {label}" if replace_invalid
               else f"Données structurées pour {label}"), summary=proposal.explication, payload=payload,
        compliance=compliance)
    ctx.log(f"Technical SEO : JSON-LD #{pid} pour {path}")
    return pid


# ---- Liens internes vers les pages qui vendent ---------------------------------------------

def _target_queries(ctx: Context, url: str) -> list[str]:
    if ctx.gsc is None:
        return []
    start, end = period(28, today=ctx.today)
    rows = [r for r in ctx.gsc.query(start, end, ["query", "page"], 1000)
            if tech_crawl._norm(r.keys[1]).rstrip("/") == tech_crawl._norm(url).rstrip("/")]
    return [r.keys[0] for r in sorted(rows, key=lambda r: -r.impressions)[:8]]


def related_pages(snap: dict, target: str, n: int = 3, shallow: bool = False) -> list[str]:
    """Pages du site les plus proches du sujet de la cible (mots communs du title et de l'adresse) :
    là où un lien vers elle est naturel pour le lecteur."""
    def words(u: str) -> set[str]:
        p = snap["pages"].get(u) or {}
        txt = normalize(f"{urlparse(u).path.replace('-', ' ').replace('/', ' ')} {p.get('title', '')} {p.get('h1', '')}")
        return {w for w in txt.split() if len(w) > 3 and w not in ("avocat", "cabinet", "scale", "blog")}
    tw = words(target)
    cands = [u for u, _ in tech_crawl.ok_pages(snap["pages"]) if tech_crawl._norm(u) != target]
    depth = lambda u: (snap["pages"].get(u) or {}).get("profondeur", 99)  # noqa: E731
    if shallow:  # page trop profonde : le lien doit venir d'une page proche de l'accueil
        cands = [u for u in cands if depth(u) <= 2] or cands
    scored = sorted(cands, key=lambda u: (-len(words(u) & tw), depth(u) if shallow else 0,
                                          not tech_crawl.is_article(u), u))
    return scored[:n]


def propose_orphan_links(ctx: Context, url: str, motif: str = "orpheline") -> int | None:
    """Page orpheline ou trop profonde : liens depuis les pages les plus proches de son sujet
    (et proches de l'accueil pour une page profonde). Damien valide ou corrige chaque phrase."""
    snap = latest(ctx.db)
    if not snap:
        return None
    target = tech_crawl._norm(url)
    return propose_links(ctx, snap, target=target, orpheline=motif,
                         sources=related_pages(snap, target, shallow=motif == "profondeur"))


LINK_CODES = ("orpheline", "profondeur", "sans_lien_offre")


def propose_links_for(ctx: Context, code: str, max_targets: int = 5) -> int:
    """Bouton de la page Technique : propositions de liens pour un type de problème. Renvoie le nombre de cartes."""
    snap = latest(ctx.db) or {}
    if code == "sans_lien_offre":
        n = 0
        while n < 3 and propose_links(ctx, snap):
            n += 1
        return n
    urls = [i["url"] for i in snap.get("issues", []) if i["code"] == code][:max_targets]
    return sum(1 for u in urls if propose_orphan_links(ctx, u, motif=code))


def propose_links(ctx: Context, snap: dict | None = None, target: str | None = None,
                  mission: dict | None = None, sources: list[str] | None = None,
                  orpheline: bool | str = False) -> int | None:
    """Phrases exactes à modifier dans des articles pour faire un lien vers une page qui vend (ou orpheline)."""
    snap = snap or latest(ctx.db)
    m = (snap or {}).get("maillage") or {}
    stats = m.get("par_page") or {}
    if target:
        target = tech_crawl._norm(target)
    else:  # la page qui vend la moins soutenue par les articles
        candidates = [(u, v) for u, v in stats.items() if v["articles_sans_lien"]
                      and not ctx.db.has_open_dedup(f"liens:{urlparse(u).path or '/'}")]
        if not candidates:
            return None
        target = min(candidates, key=lambda x: (x[1]["pages_qui_y_menent_dans_le_texte"], x[0] != m["pages_qui_vendent"][0]))[0]
    key = f"liens:{urlparse(target).path or '/'}"
    if ctx.db.has_open_dedup(key):
        return None
    sources = sources or (stats.get(target) or {}).get("articles_sans_lien") or [
        u for u in snap["pages"] if tech_crawl.is_article(u) and snap["pages"][u].get("status") == 200
        and tech_crawl._norm(u) != target]
    articles = []
    for u in sources[:3]:
        info = ctx.site.page(u)
        if info and info.text:
            articles.append((u, info))
    if not articles:
        return None
    tinfo = ctx.site.page(target)
    prompt = (
        ({"profondeur": "Page trop profonde (plus de 3 clics depuis l'accueil : Google la visite peu). "}.get(
            orpheline, "Page orpheline (aucun lien interne n'y mène : Google et les lecteurs ne la trouvent pas). ")
         if orpheline else "")
        + f"Page {'cible' if orpheline else 'qui vend'} : {target}\nTitle : {tinfo.title if tinfo else ''}\nH1 : {tinfo.h1 if tinfo else ''}\n"
        f"Requêtes Google de cette page : {', '.join(_target_queries(ctx, target)) or 'inconnues'}\n"
        f"Ancres déjà utilisées vers elle : {json.dumps((stats.get(target) or {}).get('ancres', {}), ensure_ascii=False)}\n\n"
        + "\n\n".join(f"### Article {u}\n{i.text[:5000]}" for u, i in articles)
        + "\n\nPour chaque article (une suggestion par article au plus), choisis UNE phrase existante où un lien "
        f"vers la page {'cible' if orpheline else 'qui vend'} est naturel et utile au lecteur. Copie cette phrase mot pour mot, puis réécris-la "
        "avec le moins de changements possible pour y placer une ancre descriptive et variée (pas « cliquez ici », "
        "pas toujours la même ancre). Si aucun passage ne s'y prête, n'en propose pas."
        + (f"\n\nMission du SEO Director : {mission.get('consigne', '')}" if mission else "")
    )
    plan = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=LinkPlan,
                              effort="medium", max_tokens=8000)
    texts = {u: normalize(i.text) for u, i in articles}
    kept = []
    for sug in plan.suggestions:
        src = tech_crawl._norm(sug.page_source)
        if src in texts and normalize(sug.phrase_existante)[:80] in texts[src] \
                and normalize(sug.ancre) in normalize(sug.nouvelle_phrase):
            kept.append(sug.model_dump() | {"page_source": src})
    if not kept:
        ctx.log("Technical SEO : aucune suggestion de lien vérifiable (phrases introuvables), rien proposé.")
        return None
    label = "l'accueil" if target == tech_crawl._norm(ctx.settings.site_url) else urlparse(target).path
    if orpheline:
        label += " (page trop profonde)" if orpheline == "profondeur" else " (page orpheline)"
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="internal_links", run_id=ctx.run_id, dedup_key=key,
        title=f"{len(kept)} lien(s) interne(s) vers {label}", summary=plan.resume,
        payload={"cible": target, "suggestions": kept, "orpheline": bool(orpheline), "motif": orpheline or "",
                 "etapes": ("Pour chaque article : ouvre la page dans le Designer, double-clique sur le texte, "
                            "remplace la phrase, sélectionne l'ancre, clique sur l'icône lien et colle l'URL cible. "
                            "Publish, puis « C'est fait » : je vérifie que les liens sont bien en place.")}
                | ({"mission": mission} if mission else {}))
    ctx.log(f"Technical SEO : {len(kept)} lien(s) interne(s) proposé(s) vers {label} (#{pid})")
    return pid


# ---- Titles et metas -------------------------------------------------------------------

def _meta_payload(page: dict, info, choice: MetaChoices) -> dict:
    variants = [v.model_dump() for v in choice.variantes[:2]] or [{"angle": "", "title": "", "meta_description": ""}]
    rec = choice.recommandee if 0 <= choice.recommandee < len(variants) else 0
    payload = {
        "url": page["page"], "path": page["path"], "requete_cible": choice.requete_cible,
        "ancien_title": info.title if info else "", "ancienne_meta": info.meta_description if info else "",
        "variantes": variants, "choix": rec, "recommandee": rec,
        "serp": choice.serp, "cannibalisation": choice.cannibalisation, "justification": choice.justification,
        "donnees": {k: page[k] for k in ("clicks", "impressions", "ctr", "position", "expected_ctr") if k in page},
    }
    return select_variant(payload, rec)


def select_variant(payload: dict, index: int) -> dict:
    v = payload["variantes"][index]
    return payload | {
        "choix": index, "title": v["title"], "meta_description": v["meta_description"],
        "alertes_longueur": [msg for cond, msg in (
            (len(v["title"]) > TITLE_MAX, f"Title de {len(v['title'])} caractères (> {TITLE_MAX})"),
            (len(v["meta_description"]) > META_MAX, f"Meta de {len(v['meta_description'])} caractères (> {META_MAX})"),
        ) if cond],
    }


def _cannibalisation(ctx: Context, url: str, queries: list[str]) -> list[dict]:
    """Nos autres pages qui reçoivent des impressions sur les mêmes requêtes."""
    if ctx.gsc is None or not queries:
        return []
    start, end = period(28, today=ctx.today)
    wanted = {normalize(q) for q in queries}
    out = []
    for r in ctx.gsc.query(start, end, ["query", "page"], 1000):
        if normalize(r.keys[0]) in wanted and tech_crawl._norm(r.keys[1]).rstrip("/") != tech_crawl._norm(url).rstrip("/") \
                and r.impressions >= 10:
            out.append({"requete": r.keys[0], "autre_page": r.keys[1], "impressions": round(r.impressions),
                        "position": round(r.position, 1)})
    return sorted(out, key=lambda x: -x["impressions"])[:10]


FINISH_META = "proposer_balises"


def _ask(ctx: Context, page: dict, info, extra: str = "") -> MetaChoices:
    cannib = _cannibalisation(ctx, page["page"], page.get("top_queries") or [])
    prompt = (
        f"Page : {page['page']}\n"
        f"Données GSC 28 j : {json.dumps({k: page.get(k) for k in ('clicks', 'impressions', 'ctr', 'position', 'expected_ctr', 'top_queries')}, ensure_ascii=False)}\n"
        f"Title actuel : {info.title if info else 'inconnu'}\n"
        f"Meta actuelle : {info.meta_description if info else 'inconnue'}\n"
        f"H1 : {info.h1 if info else 'inconnu'}\n"
        f"Autres pages du site sur les mêmes requêtes (cannibalisation possible) : {json.dumps(cannib, ensure_ascii=False) or 'aucune'}\n\n"
        "1. Cherche la requête cible sur Google (web_search) et regarde les titles des résultats concurrents.\n"
        "2. Propose 2 versions (title + meta description) d'angle différent qui se démarquent, et recommande-en une.\n"
        f"Termine en appelant {FINISH_META}." + extra
    )
    finish = tool(FINISH_META, "Rends tes 2 propositions de title et meta description.",
                  **{k: v for k, v in strict_schema(MetaChoices).items() if k in ("properties", "required")})
    out = ctx.llm.run_agent(system=ctx.system_prompt(AGENT), prompt=prompt, tools=[finish], handlers={},
                            finish_tool=FINISH_META, max_turns=6, effort="medium", web_search=True)
    return MetaChoices.model_validate(out)


def _store_meta(ctx: Context, page: dict, info, choice: MetaChoices, *, key: str, title: str, summary: str,
                mission: dict | None = None, parent_id: int | None = None) -> int:
    payload = _meta_payload(page, info, choice) | ({"mission": mission} if mission else {})
    compliance = review(ctx, "balise title et meta description",
                        {k: payload[k] for k in ("url", "variantes", "justification")})
    return ctx.db.add_proposal(agent=AGENT, kind="meta_update", run_id=ctx.run_id, dedup_key=key, title=title,
                               summary=summary, payload=payload, compliance=compliance, parent_id=parent_id)


def propose_meta_updates(ctx: Context, analysis, limit: int) -> list[int]:
    created: list[int] = []
    for page in analysis.low_ctr_pages:
        if len(created) >= limit:
            break
        key = f"meta:{page['path']}"
        if ctx.db.has_open_dedup(key):
            continue
        info = ctx.site.page(page["page"])
        pid = _store_meta(
            ctx, page, info, _ask(ctx, page, info), key=key,
            title="Nouveau title / meta pour " + ("la page d'accueil" if page["path"] == "/" else page["path"]),
            summary=f"CTR {page['ctr'] * 100:.1f} % en position {page['position']} (attendu ~{page['expected_ctr'] * 100:.0f} %)".replace(".", ","))
        ctx.log(f"Technical SEO : proposition meta #{pid} pour {page['path']}")
        created.append(pid)
    return created


def revise_alts(ctx: Context, old: dict) -> int | None:
    """Textes alternatifs repris selon le retour de Damien (les autres cartes techniques n'ont rien à réécrire)."""
    d = old["payload"]
    if d.get("code") != "alt_manquant":
        return None
    extra = "Ta proposition précédente : " + "; ".join(f"{a['src'].rsplit('/', 1)[-1]} = « {a['alt']} »"
                                                       for a in d.get("alts", []))
    alts = alt_suggestions(ctx, d.get("pages", []), feedback=f"{old['feedback']}\n{extra}")
    pid = ctx.db.add_proposal(agent=AGENT, kind="tech_fix", run_id=ctx.run_id, dedup_key=old.get("dedup_key"),
                              title=old["title"] + " (v. corrigée)", summary=old["summary"],
                              payload=d | {"alts": alts}, parent_id=old["id"])
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def revise_meta(ctx: Context, old: dict) -> int:
    payload = old["payload"]
    page = {"page": payload["url"], "path": payload["path"], **payload.get("donnees", {}), "top_queries": []}
    info = ctx.site.page(payload["url"])
    extra = (
        f"\n\nTa proposition précédente : title « {payload['title']} », meta « {payload['meta_description']} ».\n"
        f"Retour de Damien à appliquer : {old['feedback']}"
    )
    pid = _store_meta(ctx, page, info, _ask(ctx, page, info, extra), key=old.get("dedup_key"),
                      title=old["title"] + " (v. corrigée)", summary=old["summary"],
                      mission=payload.get("mission"), parent_id=old["id"])
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def mission_meta(ctx: Context, mission: dict) -> int | None:
    """Mission confiée par le SEO Director : retravailler le title/meta d'une page précise."""
    url = mission["cible"]
    path = urlparse(url).path or "/"
    key = f"meta:{path}"
    if ctx.db.has_open_dedup(key):
        ctx.log(f"Technical SEO : mission meta {path} ignorée (déjà en cours ou traitée récemment).")
        return None
    page = {"page": url, "path": path, "clicks": 0, "impressions": 0, "ctr": 0, "position": 0, "top_queries": []}
    if ctx.gsc is not None:
        start, end = period(28, today=ctx.today)
        rows = ctx.gsc.query(start, end, ["query", "page"], row_limit=200,
                             filters={"page": path if path != "/" else url})
        rows = [r for r in rows if (urlparse(r.keys[1]).path or "/").rstrip("/") == path.rstrip("/")]
        if rows:
            imps = sum(r.impressions for r in rows)
            clicks = sum(r.clicks for r in rows)
            pos = sum(r.position * r.impressions for r in rows) / imps if imps else 0
            page.update(clicks=round(clicks), impressions=round(imps), ctr=round(clicks / imps, 4) if imps else 0,
                        position=round(pos, 1), expected_ctr=expected_ctr(pos),
                        top_queries=[r.keys[0] for r in sorted(rows, key=lambda r: -r.impressions)[:8]])
    info = ctx.site.page(url)
    extra = (
        f"\n\nMission confiée par le SEO Director. Requête visée : « {mission.get('requete', '')} ».\n"
        f"Consigne : {mission.get('consigne', '')}\nEnjeu business : {mission.get('justification_business', '')}"
    )
    pid = _store_meta(ctx, page, info, _ask(ctx, page, info, extra), key=key,
                      title="Nouveau title / meta pour " + ("la page d'accueil" if path == "/" else path),
                      summary=mission.get("justification_business", ""), mission=mission)
    ctx.log(f"Technical SEO : mission meta #{pid} ({path})")
    return pid


def mission_maillage(ctx: Context, mission: dict) -> int | None:
    return propose_links(ctx, target=mission.get("cible") or None, mission=mission)


def mission_audit(ctx: Context, mission: dict) -> list[int]:
    """Mission « audit » du Director : transformer les problèmes sérieux du dernier contrôle en corrections."""
    snap = latest(ctx.db)
    if not snap:
        return []
    created = fix_cards(ctx, [i for i in snap["issues"] if i["gravite"] != "mineur"], mission)
    cible = mission.get("cible") or ""
    if cible.startswith("http") and not snap["pages"].get(tech_crawl._norm(cible), {}).get("jsonld"):
        pid = propose_schema(ctx, cible, mission)
        if pid:
            created.append(pid)
    return created

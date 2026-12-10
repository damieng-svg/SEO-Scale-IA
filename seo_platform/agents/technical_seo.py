"""Technical SEO : contrôle technique quotidien (sans IA), corrections avec la marche à suivre dans Webflow
et revérification, données structurées pour les IA, vitesse, et titles / metas écrits en regardant Google."""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urlparse

from .. import tech_crawl
from ..analysis import expected_ctr, normalize
from ..db import APPLIED, APPROVED, PENDING, REVISION, SUPERSEDED
from ..profile import get_profile, profile_block
from ..sources.gsc import period
from .base import Context
from .legal_reviewer import review
from .schemas import MetaChoices, SchemaProposal
from .tools import strict_schema, tool

AGENT = "technical_seo"
TITLE_MAX, META_MAX = 60, 155
WEEKLY_KEY = "tech_weekly_day"
BING_DAILY_MAX = 10
SPEED_PAGES = 5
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
    return {"jour": ctx.today.isoformat(), "pages": results}, issues


def daily_check(ctx: Context) -> list[str]:
    """Chaque jour : explore le site, compare avec la veille, revérifie les corrections, alerte en cas de
    régression. Une fois par semaine : vitesse (PageSpeed) et une proposition de données structurées."""
    if not hasattr(ctx.site, "fetch"):
        return []
    done: list[str] = []
    old = latest(ctx.db)
    c = tech_crawl.crawl(ctx.site, ctx.settings.site_url)
    robots, robot_issues = tech_crawl.check_robots(ctx.site, ctx.settings.site_url)
    issues = c.issues + robot_issues
    weekly = _weekly_due(ctx)
    vitesse, speed_issues = (old or {}).get("vitesse"), (old or {}).get("vitesse_issues", [])
    if weekly and ctx.pagespeed is not None:
        try:
            vitesse, speed_issues = _speed(ctx, c.pages)
            done.append(f"Vitesse mesurée (PageSpeed, {len(vitesse['pages'])} pages)")
        except Exception as exc:
            ctx.log(f"Technical SEO : PageSpeed en erreur ({exc})")
    issues += speed_issues
    snap = {"jour": ctx.today.isoformat(), "pages": c.pages, "issues": issues, "robots": robots,
            "score": tech_crawl.score(issues), "score_precedent": (old or {}).get("score"),
            "vitesse": vitesse, "vitesse_issues": speed_issues}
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
    sent = _submit_to_bing(ctx, snap)
    if sent:
        done.append(f"{sent} page(s) soumise(s) à Bing")
    if weekly:
        ctx.db.set_kv(WEEKLY_KEY, ctx.today.isoformat())
        target = _schema_target(ctx, snap)
        if target:
            pid = propose_schema(ctx, target)
            if pid:
                done.append("Données structurées proposées pour " + (urlparse(target).path or "/"))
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


def fix_cards(ctx: Context, issues: list[dict], mission: dict | None = None) -> list[int]:
    """Une carte par type de problème (toutes les pages concernées), avec la marche à suivre dans Webflow."""
    created = []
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
            continue
        if _recently_rejected(ctx, key):
            continue
        n = len(g["pages"])
        pid = ctx.db.add_proposal(
            agent=AGENT, kind="tech_fix", run_id=ctx.run_id, dedup_key=key,
            title=f"[{g['gravite']}] {g['probleme']}" + (f" ({n} pages)" if n > 1 else ""),
            summary=", ".join(urlparse(pg["url"]).path or "/" for pg in g["pages"][:4]) + (" …" if n > 4 else ""),
            payload={"code": g["code"], "gravite": g["gravite"], "probleme": g["probleme"],
                     "etapes": g["etapes_webflow"], "pages": g["pages"]} | ({"mission": mission} if mission else {}),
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
    for p in ctx.db.list_proposals(status=[PENDING, APPROVED, APPLIED], limit=300):
        d = p["payload"]
        if p["kind"] == "tech_fix" and d.get("code"):
            if p["status"] == APPLIED and (d.get("verifie") or p["created_at"] < since):
                continue
            remaining = [pg for pg in d.get("pages", []) if (d["code"], pg["url"]) in current]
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
            ctx.db.update_payload(p["id"], d | ({"pages": remaining} if p["kind"] == "tech_fix" else {}))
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


def propose_schema(ctx: Context, url: str, mission: dict | None = None) -> int | None:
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
    } | ({"mission": mission} if mission else {})
    compliance = review(ctx, "données structurées JSON-LD (informations sur l'agence affichées par Google)", payload)
    label = "la page d'accueil" if path == "/" else path
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="schema_markup", run_id=ctx.run_id, dedup_key=key,
        title=f"Données structurées pour {label}", summary=proposal.explication, payload=payload,
        compliance=compliance)
    ctx.log(f"Technical SEO : JSON-LD #{pid} pour {path}")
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

"""Content Writer : rédige l'article à partir d'un brief validé."""
from __future__ import annotations

import json
import re

from datetime import timedelta
from urllib.parse import urlparse

from .. import ai_visibility, article_review, article_tools, content_inventory, diagrams, google_rules, tech_crawl, writing_quality
from ..db import APPLIED, SUPERSEDED, now_iso
from .base import Context
from .legal_reviewer import review
from .schemas import ArticleDraft, Corrections, DiagramSet

AGENT = "content_writer"


VOICE_KEY = "voice_reference"


def _voice_reference(ctx: Context, exclude: str = "") -> dict | None:
    """Article de Damien qui marche le mieux (hors page mise à jour) : modèle de ton, relu tous les 30 jours."""
    cached = json.loads(ctx.db.get_kv(VOICE_KEY) or "null")
    if not cached or cached.get("jour", "") < (ctx.today - timedelta(days=30)).isoformat():
        cached = _refresh_voice(ctx)
    return next((c for c in (cached or {}).get("candidats", []) if c["url"] != exclude), None)


def _refresh_voice(ctx: Context) -> dict | None:
    inv = (content_inventory.latest(ctx.db).get("inventaire") or {}).get("pages", [])
    arts = sorted((r for r in inv if tech_crawl.is_article(r["url"])), key=lambda r: -(r.get("clics") or 0))
    urls = [r["url"] for r in arts]
    if not urls:
        try:
            urls = [u for u in ctx.site.sitemap_urls() if tech_crawl.is_article(u)]
        except Exception:  # noqa: BLE001
            urls = []
    cands = []
    for url in urls[:4]:
        text = _current_text(ctx, url, 6000)
        if len(text.split()) > 150:
            cands.append({"url": url, "texte": text})
        if len(cands) == 2:
            break
    if not cands:
        return None
    ref = {"jour": ctx.today.isoformat(), "candidats": cands}
    ctx.db.set_kv(VOICE_KEY, json.dumps(ref, ensure_ascii=False))
    return ref


def _current_text(ctx: Context, url: str, limit: int = 30000) -> str:
    fetch = getattr(ctx.site, "fetch", None)
    got = fetch(url) if fetch else None
    if got is not None and got.status == 200 and got.html:
        return article_tools.main_content(got.html, limit)
    info = ctx.site.page(url)
    return info.text[:limit] if info else ""


def _system(ctx: Context) -> str:
    return (ctx.system_prompt(AGENT) + "\n\n" + writing_quality.GUIDE + "\n\n" + google_rules.for_prompt(ctx.db))


def _write(ctx: Context, brief: dict, previous: dict | None = None, feedback: str = "") -> ArticleDraft:
    answers = brief.get("reponses_damien") or []
    body = {k: v for k, v in brief.items() if k not in ("reponses_damien", "alertes", "en_bref", "controle_google")}
    prompt = "Brief validé par Damien :\n" + json.dumps(body, ensure_ascii=False, indent=1)
    if answers:
        prompt += ("\n\nRéponses de Damien à tes questions : ce sont des faits réels, vécus par lui. Intègre-les "
                   "fidèlement (sans enjoliver ni ajouter de chiffres) : ce sont elles qui rendent l'article unique.\n"
                   + "\n".join(f"- {a['question']}\n  → {a['reponse']}" for a in answers))
    elif brief.get("questions_pour_damien"):
        prompt += ("\n\nDamien n'a pas répondu aux questions du brief : n'invente aucune anecdote ni chiffre à sa "
                   "place ; signale-les dans points_a_verifier.")
    if brief.get("alertes"):
        prompt += "\n\nAlertes du contrôle du brief : " + " ".join(brief["alertes"])
    if brief.get("url_existante"):
        current = _current_text(ctx, brief["url_existante"])
        prompt += (f"\n\n## Mise à jour de {brief['url_existante']} : texte actuel de la page\n"
                   + (current or "(illisible : appuie-toi sur le brief)")
                   + "\n\nRéécris l'article complet à partir de CE texte : garde mot pour mot ce qui est listé dans "
                   "a_garder (sections et requêtes qui marchent), ajoute a_ajouter, retire a_retirer, conserve le slug. "
                   "Remplis `changements` section par section (garde / ajoute / reecrit / retire).")
    voice = _voice_reference(ctx, exclude=brief.get("url_existante", ""))
    if voice:
        prompt += (f"\n\n## Modèle de ton : article de Damien qui marche le mieux ({voice['url']})\n"
                   "Imite la voix (tutoiement ou vouvoiement, longueur des phrases, façon d'expliquer), jamais le "
                   "contenu.\n" + voice["texte"])
    prompt += (f"\n\nPlace le marqueur {article_tools.CTA_MARK} là où doit apparaître l'encadré « analyse offerte » "
               "(après l'introduction et en conclusion, comme le prévoit le brief) : il sera remplacé automatiquement.")
    if previous:
        prompt += (
            "\n\nVersion précédente de l'article (à corriger) :\n"
            + json.dumps({k: v for k, v in previous.items() if k not in ("pret_a_coller", "controle_google")},
                         ensure_ascii=False)[:60000]
            + f"\n\nRetour de Damien à appliquer : {feedback}"
        )
    return ctx.llm.structured(system=_system(ctx), prompt=prompt, schema=ArticleDraft,
                              effort="high", max_tokens=64000)


def check_draft(draft: ArticleDraft, keyword: str) -> list[str]:
    """Règles de Google vérifiables sans IA sur l'article rédigé."""
    out = []
    g = lambda rule, msg: out.append(f"Règle Google « {rule} » : {msg}")  # noqa: E731
    if len(draft.meta_title) > 60:
        g("titre-descriptif", f"meta title de {len(draft.meta_title)} caractères (60 max).")
    if len(draft.meta_description) > 155:
        g("meta-unique", f"meta description de {len(draft.meta_description)} caractères (155 max).")
    if google_rules.repeated_words(draft.meta_title):
        g("titre-bourrage", "mot répété dans le title : " + ", ".join(google_rules.repeated_words(draft.meta_title)))
    exa = google_rules.exaggerations(draft.meta_title + " " + draft.titre_h1)
    if exa:
        g("titre-exageration", "exagération dans le titre : " + ", ".join(exa))
    if not set(google_rules.words(draft.titre_h1)) & set(google_rules.words(draft.meta_title)):
        g("titre-h1", "H1 et title sans rapport : Google réécrirait le title.")
    density = google_rules.keyword_density(draft.corps_html, keyword)
    if density > 0.03:
        g("spam-bourrage", f"« {keyword} » pèse {density:.1%} des mots : à alléger.")
    anchors = re.findall(r"<a\b[^>]*>(.*?)</a>", draft.corps_html, flags=re.S | re.I)
    generic = [a for a in anchors if re.sub(r"<[^>]+>", "", a).strip().lower() in google_rules.GENERIC_ANCHORS]
    if generic:
        g("liens-ancres", "ancre(s) non descriptive(s) : " + ", ".join(generic))
    if not draft.signature_auteur.strip():
        g("eeat-qui", "pas de signature d'auteur.")
    if not draft.sources:
        g("eeat-sources", "aucune source citée.")
    if not draft.images or any(not i.alt.strip() for i in draft.images):
        g("medias", "visuels manquants ou sans texte alternatif.")
    paragraphs = re.findall(r"<p\b[^>]*>(.*?)</p>", draft.corps_html, flags=re.S | re.I)
    long_p = [x for x in paragraphs if len(re.sub(r"<[^>]+>", " ", x).split()) > 120]
    if long_p:
        g("structure-lisible", f"{len(long_p)} paragraphe(s) de plus de 120 mots.")
    return out


def _legal(ctx: Context, d: dict) -> dict:
    return review(ctx, "article de blog", {
        "titre": d["titre_h1"], "meta_title": d["meta_title"], "meta_description": d["meta_description"],
        "chapo": d["chapo"], "corps_html": d["corps_html"], "faq": d["faq"]})


def _issues(compliance: dict, revue: dict, alertes: list[str]) -> list[str]:
    out = [f"Déontologie ({i['gravite']}) : « {i['extrait']} » → {i['correction_proposee']}"
           for i in compliance.get("problemes", []) if i["gravite"] in ("bloquant", "a_corriger")]
    out += [f"Règle Google « {c['regle_id']} » ({c.get('gravite')}) : « {c.get('extrait', '')} » {c['constat']} → "
            f"{c['correction']}" for c in google_rules.must_fix(revue)]
    return out + alertes


def _correct(ctx: Context, d: dict, issues: list[str]) -> list[dict]:
    """Correction ciblée : remplacements exacts appliqués par le code (pas de réécriture complète)."""
    prompt = ("Les relecteurs ont trouvé ces problèmes dans l'article. Corrige UNIQUEMENT ces passages : pour "
              "chacun, copie le passage exact (avant) et donne sa version corrigée (après). Ne touche à rien "
              "d'autre. Si le meta title ou la meta description sont en cause, donne leur nouvelle version.\n\n"
              + "\n".join(f"- {i}" for i in issues)
              + "\n\nArticle :\n" + json.dumps({k: d[k] for k in ("titre_h1", "meta_title", "meta_description",
                                                                    "chapo", "corps_html", "faq")}, ensure_ascii=False))
    fix = ctx.llm.structured(system=_system(ctx), prompt=prompt, schema=Corrections, effort="medium", max_tokens=12000)
    log = article_tools.apply_replacements(d, [r.model_dump() for r in fix.remplacements])
    for k in ("meta_title", "meta_description"):
        if getattr(fix, k).strip():
            log.append({"avant": d[k], "apres": getattr(fix, k), "raison": k.replace("_", " "), "applique": True})
            d[k] = getattr(fix, k)
    return log


def _diagrams(ctx: Context, d: dict, corpus: str) -> None:
    """Les visuels de type « schéma » sont décrits par l'IA puis dessinés en SVG par le code."""
    idx = [i for i, m in enumerate(d.get("images", [])) if m["type"] == "schema"]
    if not idx:
        return
    text = re.sub(r"<[^>]+>", " ", d["corps_html"])[:12000]
    prompt = ("Décris chaque schéma à dessiner pour cet article, uniquement avec des informations présentes dans "
              "l'article (aucun chiffre nouveau). Choisis le type qui sert le lecteur : etapes (processus), "
              "comparaison (2 colonnes), chiffres (3 ou 4 chiffres clés sourcés), liste (points clés).\n\n"
              + "\n".join(f"- image_index {i} : {d['images'][i]['description']} (emplacement : "
                           f"{d['images'][i]['emplacement']})" for i in idx)
              + f"\n\nArticle « {d['titre_h1']} » :\n{text}")
    out = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=DiagramSet, effort="low",
                             max_tokens=6000)
    for spec in out.schemas:
        if spec.image_index not in idx:
            continue
        sd = spec.model_dump()
        m = d["images"][spec.image_index]
        flat = " ".join(f"{e['libelle']} {e['detail']} {e['valeur']}" for e in sd["elements"])
        m |= {"schema": sd, "svg": diagrams.render(sd),
              "fichier": f"{diagrams.slug(m['alt'] or spec.titre)}.svg",
              "chiffres_a_verifier": [f["chiffre"] for f in article_tools.unverified_facts(
                  "<p>" + flat + "</p>", corpus + " " + text)]}


def _sources_check(ctx: Context, sources: list[str]) -> list[dict]:
    out = []
    for src in sources[:6]:
        m = re.search(r"https?://\S+", src)
        if not m:
            continue
        url = m.group(0).rstrip(").,;")
        info = ctx.site.page(url)
        out.append({"url": url, "lisible": bool(info), "titre": info.title if info else ""})
    return out


def _save(ctx: Context, brief_proposal: dict, draft: ArticleDraft, parent_id: int | None, suffix: str = "") -> int:
    bp = brief_proposal["payload"]
    d = draft.model_dump()
    keyword = bp.get("mot_cle_principal", "")
    compliance = _legal(ctx, d)
    alertes = check_draft(draft, keyword) + writing_quality.check(d, bp)[0]
    revue = google_rules.review(ctx, "article rédigé, avant publication", {
        "brief": {k: bp.get(k) for k in ("mot_cle_principal", "angle", "apport_original", "reponses_damien",
                                          "auteur", "serp")}, "article": d}, keyword=keyword)
    issues = _issues(compliance, revue, alertes)
    corrections: list[dict] = []
    if issues:
        corrections = _correct(ctx, d, issues)
        alertes = check_draft(ArticleDraft.model_validate(d), keyword) + writing_quality.check(d, bp)[0]
        failed = google_rules.must_fix(revue)
        if failed:  # contre-vérification des seuls points corrigés
            revue = google_rules.apply_recheck(revue, google_rules.review(
                ctx, "article corrigé", {k: d[k] for k in ("titre_h1", "meta_title", "meta_description", "chapo",
                                                          "corps_html", "faq")},
                only=[c["regle_id"] for c in failed], previous=failed))
        if any(i["gravite"] in ("bloquant", "a_corriger") for i in compliance.get("problemes", [])):
            compliance = _legal(ctx, d)  # la déontologie est revérifiée après correction
    second = article_review.second_opinion(ctx, d, revue)
    if second:
        revue["second_avis"] = second
    update = bp.get("type") == "mise_a_jour" and bool(bp.get("url_existante"))
    if update and not d.get("changements"):
        alertes.append("Mise à jour sans le détail de ce qui change : compare avec la page en ligne avant de publier.")
    corpus = json.dumps(bp, ensure_ascii=False) + " " + " ".join(d.get("sources", []))
    facts = article_tools.unverified_facts(d["corps_html"] + " " + " ".join(q["reponse"] for q in d["faq"]), corpus)
    try:
        _diagrams(ctx, d, corpus)
    except Exception as exc:  # noqa: BLE001 - un schéma raté ne bloque pas l'article
        ctx.log(f"Content Writer : schémas non générés ({exc})")
    url = bp.get("url_existante") or ctx.settings.site_url.rstrip("/") + "/blog/" + d["slug"]
    payload = d | {
        "brief_id": brief_proposal["id"], "type": bp.get("type", "nouvel_article"),
        "url_existante": bp.get("url_existante", ""), "mot_cle_principal": keyword,
        "controle_google": {"regles_verifiees": len(google_rules.all_rules(ctx.db)), "alertes": alertes,
                            "revue": revue},
        "ecriture": writing_quality.check(d, bp)[1],
        "corrections_auto": corrections, "faits_a_verifier": facts,
        "sources_verifiees": _sources_check(ctx, d.get("sources", [])),
        "pret_a_coller": article_tools.webflow_package(d, site_url=ctx.settings.site_url, url=url,
                                                        today=ctx.today.isoformat(), update=update),
    }
    words = len(re.sub(r"<[^>]+>", " ", d["corps_html"]).split())
    verdict = compliance["verdict"].replace("_", " ")
    n_fixed = sum(c["applique"] for c in corrections)
    rest = len(alertes) + len(facts)
    return ctx.db.add_proposal(
        agent=AGENT, kind="article_draft", run_id=ctx.run_id, parent_id=parent_id,
        dedup_key=f"article:{brief_proposal['id']}",
        title=f"Article : {d['titre_h1']}{suffix}",
        summary=(f"~{words} mots · déontologie : {verdict}"
                 + (f" · {n_fixed} passage(s) corrigé(s) automatiquement" if n_fixed else "")
                 + (f" · {rest} point(s) à vérifier par toi" if rest else " · rien à vérifier") + f". {d['chapo']}"),
        payload=payload, compliance=compliance,
    )


def write_from_approved_briefs(ctx: Context, limit: int) -> list[int]:
    created = []
    for brief in reversed(ctx.db.list_proposals(status="approved", kind="content_brief")):
        if len(created) >= limit:
            break
        draft = _write(ctx, brief["payload"])
        pid = _save(ctx, brief, draft, parent_id=brief["id"])
        ctx.db.set_status(brief["id"], APPLIED, applied_at=now_iso(), apply_result=f"Article rédigé (#{pid})")
        ctx.log(f"Content Writer : article #{pid} depuis le brief #{brief['id']}")
        created.append(pid)
    return created


def revise_article(ctx: Context, old: dict) -> int:
    brief = ctx.db.get_proposal(old["payload"]["brief_id"]) or {"id": old["payload"]["brief_id"], "payload": {}}
    draft = _write(ctx, brief["payload"], previous=old["payload"], feedback=old["feedback"] or "")
    pid = _save(ctx, brief, draft, parent_id=old["id"], suffix=" (v. corrigée)")
    ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


# ---- Après publication -----------------------------------------------------------------

def mark_published(db, pid: int, url: str) -> bool:
    """Damien a collé l'article dans Webflow et publié : la mesure d'impact part de ce jour et de cette URL."""
    p = db.get_proposal(pid)
    if not p or p["kind"] != "article_draft" or p["status"] != "approved" or not url.startswith("http"):
        return False
    db.update_payload(pid, p["payload"] | {"url_publiee": url.strip()})
    db.set_status(pid, APPLIED, applied_at=now_iso(), apply_result=(
        "Publié. Demain : vérification de la page en ligne, envoi à Bing, liens internes proposés ; mesure à J+14 et J+28."))
    return True


def after_publication(ctx: Context) -> list[str]:
    done = []
    for p in ctx.db.list_proposals(status="applied", kind="article_draft", limit=50):
        d = p["payload"]
        url = d.get("url_publiee")
        if not url or (d.get("verif_publication") or {}).get("ok") or len((d.get("verif_publication") or {}).get(
                "essais", [])) >= 7:
            continue
        got = ctx.site.fetch(url) if hasattr(ctx.site, "fetch") else None
        html = got.html if got is not None else ""
        problems = []
        if got is None or got.status != 200:
            problems.append(f"la page répond {got.status if got else 'pas'} au lieu de 200")
        else:
            if re.search(r'<meta[^>]+name=["\']robots["\'][^>]+noindex', html, re.I):
                problems.append("la page est en noindex")
            canon = re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)', html, re.I)
            if canon and urlparse(canon.group(1)).path.rstrip("/") != urlparse(url).path.rstrip("/"):
                problems.append(f"la canonique pointe vers {canon.group(1)}")
            if d.get("meta_title") and d["meta_title"][:25].lower() not in html.lower():
                problems.append("le title en ligne n'est pas celui de l'article")
            if "#rdv" not in html and "cal.com" not in html:
                problems.append("aucun lien de réservation trouvé sur la page")
        verif = d.get("verif_publication") or {"essais": []}
        verif["essais"].append(ctx.today.isoformat())
        verif |= {"ok": not problems, "problemes": problems, "jour": ctx.today.isoformat()}
        if not problems:
            if ctx.bing is not None and hasattr(ctx.bing, "submit_urls"):
                try:
                    verif["bing"] = bool(ctx.bing.submit_urls([url]))
                except Exception as exc:  # noqa: BLE001
                    ctx.log(f"Content Writer : envoi Bing en erreur ({exc})")
            from . import technical_seo

            verif["page"] = article_review.html_checks(html, d)
            try:
                verif["visuel"] = article_review.visual_review(ctx, url, d)
            except Exception as exc:  # noqa: BLE001
                ctx.log(f"Content Writer : relecture visuelle en erreur ({exc})")
            if d.get("questions_cles"):
                verif["questions_panel"] = ai_visibility.add_article_questions(
                    ctx.db, url, d["questions_cles"], ctx.today)
            try:
                verif["liens_internes"] = technical_seo.propose_links(ctx, target=url)
            except Exception as exc:  # noqa: BLE001
                ctx.log(f"Content Writer : liens internes non proposés ({exc})")
        ctx.db.update_payload(p["id"], d | {"verif_publication": verif})
        done.append(f"Article publié vérifié : {url}" + ("" if not problems else f" ({len(problems)} problème(s))"))
    return done

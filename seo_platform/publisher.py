"""Exécution des propositions validées par Damien.

- meta_update   -> title/meta modifiés dans Webflow (site de travail, publication manuelle)
- article_draft -> article créé (ou mis à jour) en brouillon dans la collection Blog
- content_brief -> rien ici : le Content Writer le rédige au prochain passage
- schema_markup -> JSON-LD écrit dans Webflow (champ de balisage de la page) si Webflow est connecté
- tech_fix « images sans alt » -> textes alternatifs écrits dans la médiathèque Webflow si connecté
- autres tech_fix, liens internes, tests de conversion -> à faire dans Webflow par Damien (l'API ne modifie
  pas le texte des pages), revérifiés par le contrôle technique
Tout ce qui est écrit dans Webflow attend ensuite le bouton « Publier dans Webflow » du tableau de bord.
"""
from __future__ import annotations

import json
from urllib.parse import urlparse

from .config import Settings
from .db import APPLIED, APPLY_FAILED, Database, now_iso
from .sources.webflow import Webflow, WebflowError


def _blog_slug(path: str) -> str | None:
    parts = [p for p in path.split("/") if p]
    return parts[1] if len(parts) == 2 and parts[0] == "blog" else None


def apply(db: Database, settings: Settings, proposal: dict, webflow: Webflow | None = None) -> str:
    kind = proposal["kind"]
    if kind == "content_brief":
        return "Brief validé : le Content Writer le rédigera au prochain passage."
    if kind == "strategy_update":
        db.set_kv("seo_plan", proposal["payload"]["plan"])
        db.set_kv("seo_plan_validated_at", now_iso())
        db.set_status(proposal["id"], APPLIED, applied_at=now_iso(), apply_result="Nouveau plan SEO en vigueur.")
        return "Nouveau plan SEO en vigueur."
    if kind == "google_rules":
        from . import google_rules

        n = google_rules.add_rules(db, proposal["payload"].get("regles", []), now_iso()[:10])
        msg = f"{n} règle(s) ajoutée(s) au référentiel Google : les agents les appliquent dès le prochain brief."
        db.set_status(proposal["id"], APPLIED, applied_at=now_iso(), apply_result=msg)
        return msg
    if kind == "owner_action":
        return "Action ajoutée à ta liste : clique sur « C'est fait » quand tu l'as réalisée."
    if kind == "conversion_test":
        return ("Test ajouté à « Tes actions en cours » : fais le changement dans Webflow, publie, puis clique "
                "« C'est fait ». La mesure avant / après part de ce jour-là (résultat à J+28).")
    auto = settings.webflow_enabled and (
        kind == "schema_markup" or (kind == "tech_fix" and proposal["payload"].get("code") == "alt_manquant"
                                    and proposal["payload"].get("alts")))
    if kind in ("tech_fix", "schema_markup", "internal_links") and not auto:
        return ("Ajouté à « Tes actions en cours » : fais-le dans Webflow, publie le site, puis clique « C'est fait ». "
                "Le contrôle technique du lendemain vérifie que c'est bien corrigé.")
    if kind not in ("meta_update", "article_draft", "schema_markup", "tech_fix", "tech_bundle"):
        return "Aucune action automatique pour ce type."

    if kind == "article_draft" and not settings.webflow_blog_collection_id:
        # Blog en pages statiques : l'API Webflow ne permet pas d'écrire le contenu d'une page.
        # Il reste « validé » dans tes actions jusqu'à ce que tu cliques « Publié » avec l'URL.
        return ("Article validé : colle le livrable dans Webflow (bloc « Prêt à coller »), publie, puis clique "
                "« Publié » avec l'URL. La mesure d'impact partira de ce jour-là.")
    if webflow is None and settings.webflow_enabled:
        webflow = Webflow(settings.webflow_token, settings.webflow_site_id)
    if webflow is None:
        msg = "Webflow non connecté : à appliquer à la main (le contenu validé est conservé ici)."
        db.set_status(proposal["id"], APPLIED, applied_at=now_iso(), apply_result=msg)
        return msg

    try:
        msg = {"meta_update": _apply_meta, "schema_markup": _apply_schema, "tech_fix": _apply_alts,
               "tech_bundle": _apply_bundle}.get(
            kind, _apply_article)(settings, webflow, proposal)
        if kind == "tech_bundle":
            from .agents import tech_api

            d = proposal["payload"]
            tech_api.record_attempts(db, [it for i, it in enumerate(d["items"]) if i not in set(d.get("exclus", []))])
        if kind != "article_draft":
            _queue_publish(db, proposal, msg)
            msg += " En attente de publication : bouton « Publier dans Webflow » sur le tableau de bord."
    except WebflowError as exc:
        db.set_status(proposal["id"], APPLY_FAILED, apply_result=str(exc))
        return f"Échec Webflow : {exc}"
    db.set_status(proposal["id"], APPLIED, applied_at=now_iso(), apply_result=msg)
    return msg


def _apply_meta(settings: Settings, wf: Webflow, p: dict) -> str:
    data = p["payload"]
    path = data.get("path") or urlparse(data["url"]).path
    slug = _blog_slug(path)
    fields = settings.webflow_blog_fields
    if slug and settings.webflow_blog_collection_id:
        item = wf.find_cms_item(settings.webflow_blog_collection_id, slug)
        if not item:
            raise WebflowError(f"Article « {slug} » introuvable dans la collection Blog")
        wf.update_cms_item_fields(settings.webflow_blog_collection_id, item["id"], {
            fields["meta_title"]: data["title"], fields["meta_description"]: data["meta_description"],
        })
        return f"Meta de l'article {slug} mise à jour dans Webflow."
    page_id = wf.find_page_id(path)
    if not page_id:
        raise WebflowError(f"Page {path} introuvable dans Webflow")
    wf.update_page_seo(page_id, data["title"], data["meta_description"])
    return f"Title et meta de {path} mis à jour dans Webflow."


def _apply_article(settings: Settings, wf: Webflow, p: dict) -> str:
    if not settings.webflow_blog_collection_id:
        raise WebflowError("WEBFLOW_BLOG_COLLECTION_ID non configuré")
    d, f = p["payload"], settings.webflow_blog_fields
    body = d["corps_html"]
    if d.get("faq"):
        body += "<h2>Questions fréquentes</h2>" + "".join(
            f"<h3>{q['question']}</h3><p>{q['reponse']}</p>" for q in d["faq"]
        )
    field_data = {
        f["name"]: d["titre_h1"], f["slug"]: d["slug"], f["body"]: body, f["summary"]: d["chapo"],
        f["meta_title"]: d["meta_title"], f["meta_description"]: d["meta_description"],
    }
    if d.get("type") == "mise_a_jour" and d.get("url_existante"):
        slug = _blog_slug(urlparse(d["url_existante"]).path)
        item = wf.find_cms_item(settings.webflow_blog_collection_id, slug) if slug else None
        if item:
            # On ne touche pas à l'article en ligne : la nouvelle version est créée en brouillon à part.
            field_data[f["slug"]] = f"{slug}-maj-{now_iso()[:10]}"
            field_data[f["name"]] += " (mise à jour)"
    item = wf.create_draft_item(settings.webflow_blog_collection_id, field_data)
    return f"Article créé en brouillon dans Webflow (id {item.get('id', '?')}). Relis-le puis publie-le."


def _apply_schema(settings: Settings, wf: Webflow, p: dict) -> str:
    d = p["payload"]
    path = urlparse(d["url"]).path or "/"
    page_id = wf.find_page_id(path)
    if not page_id:
        raise WebflowError(f"Page {path} introuvable dans Webflow")
    wf.set_schema_markup(page_id, json.loads(d["jsonld"]))
    return (f"Données structurées ajoutées à {path} dans Webflow (réglages SEO de la page). Si tu avais déjà collé "
            "un JSON-LD dans le custom code de cette page, retire-le pour éviter un doublon.")


def _apply_alts(settings: Settings, wf: Webflow, p: dict) -> str:
    assets = wf.list_assets()
    done, decorative, missing = 0, 0, []
    for a in p["payload"]["alts"]:
        if a.get("decorative") or not a.get("alt"):
            decorative += 1
            continue
        asset = wf.find_asset(a["src"], assets)
        if not asset:
            missing.append(a["src"].rsplit("/", 1)[-1])
            continue
        wf.update_asset_alt(asset["id"], a["alt"])
        done += 1
    msg = f"{done} texte(s) alternatif(s) écrit(s) dans la médiathèque Webflow."
    if decorative:
        msg += f" {decorative} image(s) décorative(s) : coche « Decorative » dans le Designer si ce n'est pas fait."
    if missing:
        msg += " Introuvable(s) dans la médiathèque, à faire à la main : " + ", ".join(missing[:5]) + "."
    return msg


def _apply_bundle(settings: Settings, wf: Webflow, p: dict) -> str:
    items = [it for i, it in enumerate(p["payload"]["items"]) if i not in set(p["payload"].get("exclus", []))]
    tags = [it for it in items if it["type"] == "balises"]
    alts = [it for it in items if it["type"] == "alt"]
    done_tags, missing = 0, []
    pages = wf.list_pages() if tags else []
    for it in tags:
        page_id = next((pg["id"] for pg in pages if ((pg.get("publishedPath") or "/" + (pg.get("slug") or ""))
                                                     .rstrip("/") or "/") == (it["path"].rstrip("/") or "/")), None)
        if not page_id:
            missing.append(it["path"])
            continue
        wf.update_page_seo(page_id, it["title"], it["meta_description"], open_graph=it.get("og", False))
        done_tags += 1
    msg = f"Balises corrigées sur {done_tags} page(s)." if tags else ""
    if missing:
        msg += " Page(s) introuvable(s) dans Webflow : " + ", ".join(missing) + "."
    if alts:
        msg += " " + _apply_alts(settings, wf, {"payload": {"alts": alts}})
    return msg.strip()


# ---- Publication ---------------------------------------------------------------------------

PUBLISH_KEY = "webflow_a_publier"


def pending_publish(db: Database) -> list[dict]:
    return json.loads(db.get_kv(PUBLISH_KEY) or "[]")


def _queue_publish(db: Database, p: dict, msg: str) -> None:
    d = p["payload"]
    pages = ([d.get("url")] if d.get("url") else [pg["url"] for pg in d.get("pages", [])]
             or list(dict.fromkeys(sg["page_source"] for sg in d.get("suggestions", [])))
             or list(dict.fromkeys(it.get("url") or it.get("page") for i, it in enumerate(d.get("items", []))
                                   if i not in set(d.get("exclus", [])))))
    items = [i for i in pending_publish(db) if i["id"] != p["id"]]
    items.append({"id": p["id"], "titre": p["title"], "pages": [u for u in pages if u], "le": now_iso()[:16]})
    db.set_kv(PUBLISH_KEY, json.dumps(items, ensure_ascii=False))


def publish(db: Database, settings: Settings, webflow: Webflow | None = None) -> str:
    """Met en ligne ce qui a été écrit dans Webflow. Une seule page concernée : on ne publie qu'elle."""
    items = pending_publish(db)
    if not items:
        return "Rien à publier."
    if webflow is None:
        if not settings.webflow_enabled:
            return "Webflow non connecté."
        webflow = Webflow(settings.webflow_token, settings.webflow_site_id)
    paths = {urlparse(u).path or "/" for i in items for u in i["pages"]}
    try:
        page_id = webflow.find_page_id(next(iter(paths))) if len(paths) == 1 else None
        webflow.publish(page_id)
    except WebflowError as exc:
        return f"Échec de la publication : {exc}"
    day = now_iso()[:10]
    for i in items:
        p = db.get_proposal(i["id"])
        if p:
            db.set_status(p["id"], APPLIED, applied_at=p.get("applied_at") or now_iso(),
                          apply_result=(p.get("apply_result") or "").split(" En attente de publication")[0]
                          + (f" Publié le {day} : la mesure avant / après démarre aujourd'hui (résultat à J+28)."
                             if p["kind"] == "conversion_test"
                             else f" Publié le {day}. Le contrôle technique de demain vérifie la page en ligne."))
    db.set_kv(PUBLISH_KEY, "[]")
    db.set_kv("webflow_derniere_publication", json.dumps({"le": now_iso()[:16], "pages": sorted(paths),
                                                          "page_seule": bool(page_id)}))
    return (f"Page {next(iter(paths))} publiée." if page_id else f"Site publié ({len(items)} changement(s)).")


# ---- Séance Webflow : ce que l'API ne sait pas faire, confié à Claude dans une conversation ------------

SESSION_KINDS = ("tech_fix", "internal_links", "conversion_test")


def session_brief(db: Database, site_id: str) -> str:
    """Texte à coller dans une conversation avec Claude (connecteur Webflow) : il fait les changements
    sur la page (texte, liens, titres, images) puis Damien relit et publie."""
    items = [p for k in SESSION_KINDS for p in db.list_proposals(status="approved", kind=k, limit=30)]
    if not items:
        return ""
    lines = [f"Séance Webflow, site {site_id}. Fais ces changements avec le connecteur Webflow (sans publier), "
             "montre-moi ce que tu as changé, puis je publie et je clique « C'est fait » sur chaque carte.", ""]
    for p in sorted(items, key=lambda p: p["id"]):
        lines += card_brief(p) + [""]
    return "\n".join(lines).strip()


def asset_id_from_url(url: str) -> str | None:
    """Les images Webflow sont servies sous …/<site>/<assetId>_<nom> : l'id de l'asset est dans l'adresse."""
    import re

    m = re.search(r"/([0-9a-f]{24})_[^/]*$", url or "")
    return m.group(1) if m else None


def card_brief(p: dict) -> list[str]:
    """Le changement validé d'une carte, décrit pour la personne (ou l'agent) qui le fait dans Webflow."""
    d = p["payload"]
    lines = [f"## Carte #{p['id']} : {p['title']}"]
    if p["kind"] == "tech_fix":
        lines.append(f"Problème : {d.get('probleme') or d.get('correction', '')}")
        for pg in d.get("pages", [])[:15]:
            lines.append(f"- {pg['url']} {('(' + pg['detail'] + ')') if pg.get('detail') else ''}".rstrip())
        if d.get("alts"):
            lines += [f"- alt de {a['src']} (asset {asset_id_from_url(a['src']) or '?'}) : « {a['alt']} »"
                      + (" [décorative]" if a.get("decorative") else "") for a in d["alts"]]
        elif d.get("code") == "alt_manquant":
            lines += [f"- image sans alt sur {pg['url']} : {s} (asset {asset_id_from_url(s) or '?'})"
                      for pg in d.get("pages", []) for s in pg.get("srcs", [])[:12]]
        lines.append(f"Méthode suggérée : {d.get('etapes', '')}")
    elif p["kind"] == "internal_links":
        for sg in d.get("suggestions", []):
            lines.append(f"- Dans {sg['page_source']} : remplacer « {sg['phrase_existante']} » par "
                         f"« {sg['nouvelle_phrase']} », lien sur « {sg['ancre']} » vers {d['cible']}")
    elif p["kind"] == "owner_action":
        lines.append(f"Page concernée : {d.get('url') or '(non précisée)'}")
        lines.append("Étapes validées par Damien :\n" + str(d.get("etapes", "")))
    else:
        lines.append(f"- Page {d.get('url')} ({d.get('emplacement', '')}) : remplacer « {d.get('texte_actuel', '')} » "
                     f"par « {d.get('texte_nouveau', '')} »")
    return lines

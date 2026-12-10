"""Exécution des propositions validées par Damien.

- meta_update   -> title/meta modifiés dans Webflow (site de travail, publication manuelle)
- article_draft -> article créé (ou mis à jour) en brouillon dans la collection Blog
- content_brief -> rien ici : le Content Writer le rédige au prochain passage
- tech_fix / schema_markup -> à faire dans Webflow par Damien, revérifié par le contrôle technique
"""
from __future__ import annotations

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
    if kind in ("tech_fix", "schema_markup", "internal_links"):
        return ("Ajouté à « Tes actions en cours » : fais-le dans Webflow, publie le site, puis clique « C'est fait ». "
                "Le contrôle technique du lendemain vérifie que c'est bien corrigé.")
    if kind not in ("meta_update", "article_draft"):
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
        msg = _apply_meta(settings, webflow, proposal) if kind == "meta_update" else _apply_article(
            settings, webflow, proposal)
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
        return f"Meta de l'article {slug} mise à jour dans Webflow. Pense à publier le site."
    page_id = wf.find_page_id(path)
    if not page_id:
        raise WebflowError(f"Page {path} introuvable dans Webflow")
    wf.update_page_seo(page_id, data["title"], data["meta_description"])
    return f"Title et meta de {path} mis à jour dans Webflow. Pense à publier le site."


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

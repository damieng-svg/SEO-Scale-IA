"""Blocs ajoutés à une page, validés par Damien : bouton de réservation (pages sans moyen de réserver) ou
section de texte (contenu trop court). L'IA propose, le Legal Reviewer relit, Damien modifie ou valide ; la pose
dans Webflow est faite par le code, sans IA : insertion juste après un paragraphe existant, avec les classes
déjà utilisées sur le site (paragraphe, intertitre, bouton). Rien n'est supprimé, rien n'est publié."""
from __future__ import annotations

import html
from urllib.parse import urlparse

from ..analysis import normalize
from .base import Context
from .legal_reviewer import review
from .link_inserter import _call, _norm, _page_id, _paragraphs, _text
from .schemas import PageAddition

AGENT = "technical_seo"
KIND = "page_insert"
CTA_CODES = ("sans_cta", "cta_hors_contenu")
SECTION_CODES = ("contenu_pauvre",)
BOOKING_HINTS = ("cal.com", "#rdv", "/contact", "wa.me", "tel:")


def propose(ctx: Context, url: str, mode: str) -> int | None:
    """mode = "cta" (bouton de réservation dans le contenu) ou "section" (contenu trop court)."""
    from ..profile import get_profile, profile_block

    path = urlparse(url).path or "/"
    key = f"ajout:{mode}:{path}"
    if ctx.db.has_open_dedup(key):
        return None
    info = ctx.site.page(url)
    if info is None or not info.text:
        return None
    if mode == "cta":
        task = ("La page n'a aucun bouton de réservation dans son contenu (seulement dans le menu ou nulle part). "
                "Choisis l'endroit où un lecteur convaincu voudrait passer à l'action (après un passage qui montre "
                "un résultat ou répond à une objection), et rédige une phrase d'accroche sobre et un texte de bouton "
                "court. Pas d'urgence artificielle, pas de promesse de résultat, pas de « places limitées » inventées. "
                "titre et paragraphes restent vides.")
    else:
        task = ("La page est trop courte pour bien se positionner. Rédige UNE section utile qui manque au lecteur "
                "(intertitre H2 + 2 à 4 paragraphes courts), dans le ton de la page, sans répéter ce qui est déjà "
                "dit, sans chiffre inventé : seulement ce que la fiche de l'agence permet d'affirmer. Place-la "
                "après le paragraphe où elle s'enchaîne naturellement. accroche et bouton restent vides.")
    prompt = (f"Page : {url}\nTitle : {info.title}\nH1 : {info.h1}\n"
              f"Intertitres : {info.headings}\n\nTexte visible :\n{info.text[:7000]}\n\n"
              f"Fiche de l'agence :\n{profile_block(get_profile(ctx.db))}\n\n{task}\n"
              "Pour apres, copie mot pour mot une phrase présente dans le texte visible.")
    plan = ctx.llm.structured(system=ctx.system_prompt(AGENT), prompt=prompt, schema=PageAddition,
                              effort="medium", max_tokens=6000)
    if normalize(plan.apres)[:80] not in normalize(info.text):
        ctx.log(f"Ajout sur {path} : phrase de placement introuvable, rien proposé.")
        return None
    payload = {"url": url, "mode": mode, "apres": plan.apres, "titre": plan.titre.strip() if mode == "section" else "",
               "paragraphes": [x.strip() for x in plan.paragraphes if x.strip()] if mode == "section" else [],
               "accroche": plan.accroche.strip() if mode == "cta" else "",
               "bouton": plan.bouton.strip() if mode == "cta" else "",
               "pourquoi": plan.pourquoi}
    if (mode == "cta" and not payload["bouton"]) or (mode == "section" and not payload["paragraphes"]):
        return None
    compliance = review(ctx, "bloc ajouté à une page du site (section ou bouton de réservation)", payload)
    label = "l'accueil" if path == "/" else path
    pid = ctx.db.add_proposal(
        agent=AGENT, kind=KIND, run_id=ctx.run_id, dedup_key=key,
        title=(f"Bouton de réservation à ajouter sur {label}" if mode == "cta" else f"Section à ajouter sur {label}"),
        summary=plan.pourquoi, payload=payload, compliance=compliance)
    ctx.log(f"Technical SEO : ajout {mode} proposé sur {path} (#{pid})")
    return pid


def apply_review(db, pid: int, form: dict) -> None:
    p = db.get_proposal(pid)
    d = p["payload"]
    changed = {}
    for f in ("titre", "accroche", "bouton"):
        if f"{f}_edit" in form:
            v = (form.get(f"{f}_edit") or "").strip()
            if v != d.get(f, ""):
                changed[f] = {"ia": d.get(f, ""), "damien": v}
                d[f] = v
    if "paragraphes_edit" in form:
        paras = [x.strip() for x in (form.get("paragraphes_edit") or "").split("\n\n") if x.strip()]
        if paras != d.get("paragraphes", []):
            changed["paragraphes"] = {"ia": "\n\n".join(d.get("paragraphes", [])), "damien": "\n\n".join(paras)}
            d["paragraphes"] = paras
    if changed:
        d["modifie_par_damien"] = changed
        db.update_payload(pid, d)


def _booking(mcp, site_id: str, home_id: str | None, page_path: str) -> tuple[str, list[str]]:
    """Adresse et classes du bouton de réservation déjà utilisé sur l'accueil (même style partout)."""
    href, classes = "/contact", ["button"]
    if home_id:
        nodes = _call(mcp, "data_element_tool", site_id, home_id, [{"label": "liens", "query_elements": {"queries": [
            {"label": "l", "element_filter": {"type": "Link"}, "limit": 200}]}}])
        for n in nodes:
            h = ((n.get("settings") or {}).get("link") or {}).get("href") or (n.get("attributes") or {}).get("href") or ""
            st = n.get("styleNames") or []
            if any(k in h for k in BOOKING_HINTS) and any("button" in c for c in st):
                href, classes = h, st
                break
    if "cal.com" in href and "utm_" not in href:
        href += ("&" if "?" in href else "?") + f"utm_source=site&utm_content={page_path.strip('/') or 'accueil'}"
    return href, classes


def build_html(d: dict, para_cls: list[str], h2_cls: list[str], btn_href: str, btn_cls: list[str]) -> str:
    e = html.escape
    pc = f' class="{e(" ".join(para_cls))}"' if para_cls else ""
    parts = []
    if d.get("titre"):
        parts.append(f'<h2{f" class=\"{e(chr(32).join(h2_cls))}\"" if h2_cls else ""}>{e(d["titre"])}</h2>')
    parts += [f"<p{pc}>{e(x)}</p>" for x in d.get("paragraphes", [])]
    if d.get("accroche"):
        parts.append(f"<p{pc}>{e(d['accroche'])}</p>")
    if d.get("bouton"):
        bc = f' class="{e(" ".join(btn_cls))}"' if btn_cls else ""
        parts.append(f'<a href="{e(btn_href)}"{bc}>{e(d["bouton"])}</a>')
    return "<div>" + "".join(parts) + "</div>"


def apply(ctx, p: dict) -> dict:
    mcp, site_id = ctx.webflow_mcp, ctx.settings.webflow_site_id
    d = p["payload"]
    path = urlparse(d["url"]).path or "/"
    pid = _page_id(mcp, site_id, path)
    if not pid:
        return {"fait": False, "changements": [], "a_faire_a_la_main": f"Page {path} introuvable dans Webflow"}
    anchor = next((x for x in _paragraphs(mcp, site_id, pid) if _norm(d["apres"].strip()) in _norm(_text(x))), None)
    if anchor is None:
        return {"fait": False, "changements": [], "a_faire_a_la_main":
                f"Phrase de placement introuvable mot pour mot sur {path} (la page a peut-être changé) : rien n'a été ajouté"}
    h2_cls: list[str] = []
    if d.get("titre"):
        heads = _call(mcp, "data_element_tool", site_id, pid, [{"label": "titres", "query_elements": {"queries": [
            {"label": "h", "element_filter": {"type": "Heading"}, "limit": 50}]}}])
        h2 = [n for n in heads if n.get("type") == "Heading" and str(n.get("headingLevel") or n.get("tag") or "") in ("2", "h2")]
        h2_cls = (h2 or [n for n in heads if n.get("type") == "Heading"][1:2] or [{}])[0].get("styleNames") or []
    href, btn_cls = ("", [])
    if d.get("bouton"):
        home = _page_id(mcp, site_id, "/")
        href, btn_cls = _booking(mcp, site_id, home, path)
    code = build_html(d, anchor.get("styleNames") or [], h2_cls, href, btn_cls)
    _call(mcp, "data_whtml_builder", site_id, pid, [{"build_label": "ajout", "parent_element_id": anchor["id"],
                                                     "creation_position": "after", "html": code}])
    probe = (d.get("paragraphes") or [d.get("accroche") or ""])[0][:40]
    ok = not probe or any(_norm(probe) in _norm(_text(x)) for x in _paragraphs(mcp, site_id, pid, probe))
    what = "section « " + d["titre"] + " »" if d.get("titre") else f"bouton « {d.get('bouton')} »"
    return {"fait": ok, "changements": [{"page": path, "element": f"{what} après « {d['apres'][:60]}… »",
                                         "avant": "(rien)", "apres": " / ".join(filter(None, [d.get("titre"), *d.get(
                                             "paragraphes", []), d.get("accroche"), d.get("bouton")]))[:600]}],
            "a_faire_a_la_main": "" if ok else "Bloc envoyé mais non retrouvé à la relecture : vérifie la page dans Webflow",
            "modifications": [{"outil": "data_whtml_builder", "actions": ["insert_after"]}]}

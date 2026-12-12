"""Tableau de bord de validation (FastAPI + Jinja2)."""
from __future__ import annotations

import json
import re
import secrets
from datetime import date, datetime, timedelta, timezone
import threading
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from .. import (ai_visibility, content_inventory, costs, extras, google_rules, google_watch, keywords, leads,
               publisher, tech_crawl)
from ..agents import authority, content_strategist, conversion, image_compress, tech_api, technical_seo, webflow_agent
from ..agents.base import add_report_feedback, load_prompt, report_feedback
from ..config import Settings, load_settings
from ..profile import get_profile, objectives, save_profile
from ..db import PENDING, Database
from ..runner import build_context, run_once

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

AGENTS = [
    ("seo_director", "SEO Director", "Coordonne l'équipe, fixe les priorités et rédige ton rapport du matin."),
    ("seo_analyst", "SEO Analyst", "Dit ce qui se passe vraiment : faits chiffrés et fiables, anomalies vérifiées, hypothèses suivies."),
    ("technical_seo", "Technical SEO", "Contrôle technique quotidien, corrections Webflow revérifiées, données structurées, vitesse, titles."),
    ("content_strategist", "Content Strategist", "Mots-clés, cocons sémantiques et briefs de contenus."),
    ("content_writer", "Content Writer", "Rédige les articles à partir des briefs que tu valides."),
    ("legal_reviewer", "Legal Reviewer", "Contrôle chaque contenu au regard du RIN et des règles de publicité."),
    ("google_reviewer", "Relecteur Google", "Relit chaque brief et chaque article avec les règles de Google, et suit leurs mises à jour."),
    ("authority", "Autorité", "Fait citer SEO Scale là où Google et les IA puisent leurs sources : médias juridiques, podcasts, partenaires. Sans achat de liens."),
    ("conversion", "Conversion", "Transforme les visites en rendez-vous : entonnoir, diagnostic des pages qui vendent, comportement Clarity, tests mesurés honnêtement."),
    ("competitor_watch", "Veille concurrents", "Positions réelles sur tes requêtes clés, nouveautés et offres des concurrents, citations IA, trous à combler."),
]

# Fiche de poste de chaque agent : quand il travaille, ce qu'il lit, ce qu'il produit, ce que tu fais.
FICHES = {
    "seo_director": {
        "quand": "Plan d'action complet une fois par semaine (le lundi) ; les autres jours, contrôle rapide qui n'agit que sur l'urgent.",
        "lit": "Le profil de l'agence (objectifs, capacité, exclusivités), le plan trimestriel validé, la Search Console "
               "(qu'il interroge lui-même), nos pages et celles des concurrents, les résultats Google, tes décisions "
               "passées et l'impact mesuré des actions à 14 et 28 jours.",
        "produit": "Un diagnostic, jusqu'à 3 missions scorées par semaine (aux agents ou des actions concrètes pour toi), "
                   "le contrôle qualité des livrables, ton rapport, et le bilan prévu / réel à J+28. Il propose le plan trimestriel.",
        "toi": "Tu lis son rapport, tu valides ses missions, tu coches « C'est fait » sur tes actions, et tu notes son rapport.",
        "limites": "Raisonne business → SEO → utilisateur → rentabilité → conformité. Pas d'objectif de volume. "
                   "Toute mission a un critère de succès à 28 jours. Il ne publie rien et n'engage aucun budget.",
    },
    "seo_analyst": {
        "quand": "Chaque matin un flash court (seulement ce qui a changé) ; une fois par semaine une analyse complète avec recherche web et lecture du relevé IA.",
        "lit": "Search Console (vrais totaux, tendance 13 semaines, familles d'intention, requêtes qui rapportent), "
               "actions appliquées et leur impact, registre des rendez-vous, relevé de visibilité IA. Il creuse avec ses outils.",
        "produit": "Des faits chiffrés avec un niveau de confiance, les anomalies qu'il a vérifiées, et des hypothèses "
                   "qu'il suit d'un jour à l'autre (confirmée, infirmée, en cours).",
        "toi": "Tu lis son encadré sur le tableau de bord. Le Director s'en sert pour décider.",
        "limites": "Il ne recommande pas d'actions (c'est le Director). Il écarte les variations sur moins de 60 "
                   "impressions comme du bruit. Sa veille web est une indication, pas une capture exacte de Google.",
    },
    "technical_seo": {
        "quand": "Chaque matin, contrôle de tout le site (gratuit, sans IA) ; vitesse et une proposition de données "
                 "structurées une fois par semaine ; titles/metas et audits sur mission du SEO Director.",
        "lit": "Toutes les pages du site (codes HTTP, redirections, canoniques, noindex, robots.txt, liens, images, JSON-LD), "
               "PageSpeed, la Search Console, et pour un title : les résultats Google de la requête et la cannibalisation.",
        "produit": "Un score de santé /100 et les régressions du jour ; des corrections groupées par type avec la marche "
                   "à suivre dans Webflow ; des blocs JSON-LD prêts à coller ; 2 versions de title/meta au choix. "
                   "Il soumet les pages nouvelles ou modifiées à Bing (qui alimente ChatGPT).",
        "toi": "Tu valides, tu fais la correction dans Webflow, tu publies et tu cliques « C'est fait » : il revérifie le "
               "lendemain et te la rend si le problème est toujours là. Pour un title, tu choisis la version.",
        "limites": "Il ne modifie rien seul sur le site (sauf title/meta validés). Les corrections critiques et les régressions "
                   "arrivent seules ; les autres passent par le Director. La vitesse mesurée est celle de Google sur mobile.",
    },
    "content_strategist": {
        "quand": "Sur mission du SEO Director. L'inventaire du contenu (sans IA) est mis à jour chaque semaine, "
                 "les volumes par matière chaque mois.",
        "lit": "L'inventaire (statut de chaque page, clics « Réserver »), les résultats Google de la requête et les "
               "pages classées, nos pages, les volumes de recherche (DataForSEO, plafonné), le registre des "
               "rendez-vous, les questions où les IA ne nous citent pas, le bilan des articles à J+28.",
        "produit": "Un brief complet : volume, ce que montre Google, angle, plan, longueur, sous-sujets, passages "
                   "citables par les IA, preuves, appel à l'action, liens, title/meta, vigilance déontologique, critère J+28, "
                   "apport original, auteur, sources, visuels. Contrôlé règle par règle (règles Google) et corrigé avant envoi.",
        "toi": "Tu valides le sujet et l'angle. Le Content Writer rédige l'article le lendemain.",
        "limites": "Il ne repropose pas un mot-clé déjà en cours ou refusé depuis moins de 30 jours. Pas de page par "
                   "matière sans volume mesuré suffisant (10 recherches/mois). DataForSEO : 20 appels par mois au plus.",
    },
    "content_writer": {
        "quand": "Chaque matin, s'il y a des briefs validés (2 articles par jour au maximum).",
        "lit": "Le brief validé et tes réponses à ses questions, le texte actuel de la page s'il s'agit d'une mise à "
               "jour, ton article qui marche le mieux (modèle de ton), les règles de Google, tes retours précédents.",
        "produit": "Un article relu par le Relecteur Google et le Legal Reviewer puis corrigé automatiquement, avec "
                   "les chiffres à confirmer surlignés, « ce qui change » pour une mise à jour, et un livrable prêt à "
                   "coller dans Webflow (corps avec encadré « analyse offerte » et bloc auteur, données structurées, "
                   "réglages, fiches visuels).",
        "toi": "Tu relis et valides, tu colles le livrable dans Webflow, tu publies puis tu cliques « Publié » avec "
               "l'URL. Le lendemain : vérification en ligne, envoi à Bing, liens internes proposés ; mesure à J+14/J+28.",
        "limites": "Blog en pages statiques : la publication reste manuelle. Une seule passe de correction "
                   "automatique ; ce qui reste t'est signalé.",
    },
    "google_reviewer": {
        "quand": "Automatiquement sur chaque brief (avant qu'il t'arrive) et chaque article ; veille des annonces "
                 "de Google une fois par semaine.",
        "lit": "Le référentiel des règles de Google (page « Règles Google », chaque règle avec sa source officielle), "
               "le brief ou l'article, le blog Google Search Central et le tableau d'état de la recherche Google.",
        "produit": "Règle par règle : ok, à corriger ou non applicable, avec la correction. Sur un brief, les "
                   "corrections sont faites automatiquement avant envoi. Une carte quand Google change une règle.",
        "toi": "Tu valides les nouvelles règles issues des annonces de Google ; son avis est affiché sur chaque contenu.",
        "limites": "Il juge la conformité aux règles publiées par Google, pas le classement (que personne ne garantit). "
                   "3 annonces lues par semaine au plus.",
    },
    "legal_reviewer": {
        "quand": "Automatiquement, sur chaque title/meta et chaque article avant qu'il t'arrive.",
        "lit": "Le contenu proposé.",
        "produit": "Un verdict (conforme, à corriger, bloquant) et les passages problématiques avec une correction.",
        "toi": "Tu tranches : son avis est affiché sur chaque proposition, il ne bloque rien seul.",
        "limites": "Il signale « à vérifier » quand il n'est pas sûr d'un article du RIN : ce n'est pas un avis juridique.",
    },
    "authority": {
        "quand": "Une fois par semaine.",
        "lit": "Tes liens entrants (Bing Webmaster), les sources citées par les IA et le résumé IA de Google sur "
               "tes questions, le top 10 de tes requêtes, les médias qui ont cité tes concurrents, le web (mentions "
               "sans lien, profils de la marque), ton registre de rendez-vous.",
        "produit": "3 opportunités au plus par semaine (cible, raison mesurée, angle chiffré, message prêt à "
                   "envoyer, temps pour toi), une demande d'avis aux clients signés depuis 45 jours, les profils "
                   "de marque à corriger, une idée de contenu qui attire des liens par mois, et le suivi.",
        "toi": "Tu valides, tu envoies toi-même, tu cliques « C'est fait » ; à J+10 il te propose une relance ; "
               "tu notes le résultat (obtenu, refus, sans réponse). Un lien vu par Bing est noté tout seul.",
        "limites": "Aucun achat, échange ou réseau de liens ; vendeurs de liens écartés ; pas de recontact d'un "
                   "même site avant 6 mois ; 45 minutes par semaine pour toi au plus. Rien n'est envoyé seul.",
    },
    "conversion": {
        "quand": "Relevé Clarity chaque jour (gratuit) ; diagnostic et propositions une fois par semaine ; mesure "
                 "de chaque test à J+28.",
        "lit": "Search Console, GA4 (visites et clics « Réserver » par page), le registre des rendez-vous (dont "
               "les non venus et la raison des analyses perdues), cal.com (formulaire), Microsoft Clarity "
               "(défilement, clics de rage, clics morts, retours rapides, par page et appareil), le texte et la "
               "capture mobile de tes pages qui vendent.",
        "produit": "L'entonnoir et sa fuite principale, un diagnostic point par point de chaque page, 2 tests au "
                   "plus par semaine (emplacement Webflow, texte actuel et nouveau, hypothèse, indicateur, effet "
                   "attendu), les réponses aux objections des appels, les sessions Clarity à regarder, et le "
                   "résultat de chaque test à J+28.",
        "toi": "Tu valides, tu fais le changement dans Webflow, tu cliques « C'est fait ». Après chaque analyse "
               "perdue, tu notes la raison dans « Rendez-vous » (10 secondes) et « Pas venu » si le cabinet ne "
               "s'est pas présenté.",
        "limites": "Une seule modification testée par page à la fois. Aucune fausse urgence, aucun faux avis, "
                   "aucune promesse fausse (vérifié par le code puis le Legal Reviewer). Avec peu de visites, il "
                   "dit « pas concluant » plutôt que de crier victoire. Clarity : pas d'enregistrements par l'API.",
    },
    "competitor_watch": {
        "quand": "Une fois par semaine.",
        "lit": "La vraie page Google de tes requêtes clés (DataForSEO, plafonné), les plans de site et pages d'offre "
               "des concurrents (gratuit), le relevé de visibilité IA.",
        "produit": "Positions et mouvements, vrais concurrents du top 10, nouvelles pages et changements d'offre, "
                   "questions où les IA les citent et pas toi, sujets où ils sont classés et pas toi, une synthèse "
                   "et au plus une alerte. Le Director arbitre, le Content Strategist s'en sert pour ses briefs.",
        "toi": "Tu lis la page « Concurrents » si tu veux. Tu peux corriger leurs adresses sur « Agence & plan ».",
        "limites": "Aucune copie de leurs contenus, aucun dénigrement. Les domaines trouvés automatiquement sont à "
                   "confirmer. Suivi des positions : 10 requêtes par semaine, 50 pages Google par mois au plus.",
    },
}
AGENT_NAMES = {k: n for k, n, _ in AGENTS}
KIND_LABELS = {
    "meta_update": "Title / meta",
    "content_brief": "Brief de contenu",
    "article_draft": "Article",
    "tech_fix": "Correction technique",
    "schema_markup": "Données structurées",
    "internal_links": "Liens internes",
    "strategy_update": "Plan SEO",
    "owner_action": "Action pour toi",
    "authority_outreach": "Autorité",
    "conversion_test": "Test conversion",
    "google_rules": "Règles Google",
    "tech_bundle": "Corrections auto",
    "page_insert": "Ajout sur une page",
}
STATUS_LABELS = {
    "pending": "À valider",
    "approved": "Validé",
    "needs_revision": "Correction demandée",
    "rejected": "Refusé",
    "applied": "Appliqué",
    "apply_failed": "Échec d'application",
    "superseded": "Remplacé",
    "filtered": "Écarté par le Director",
}


def legal_reviewer_can_fix(p: dict) -> bool:
    from ..agents import legal_reviewer

    return legal_reviewer.can_fix(p)


def create_app(settings: Settings | None = None, db: Database | None = None, context_factory=None) -> FastAPI:
    settings = settings or load_settings()
    db = db or Database(settings.database_path)
    context_factory = context_factory or (lambda: build_context(settings, db))
    app = FastAPI(title="SEO Scale IA", docs_url=None, redoc_url=None)
    security = HTTPBasic()

    TEMPLATES.env.globals.update(agent_names=AGENT_NAMES, kind_labels=KIND_LABELS, status_labels=STATUS_LABELS,
                                 pending_count=lambda: len(db.list_proposals(status=PENDING, limit=500)),
                                 budget_alert=lambda: costs.alert(db))

    def paris(value: str | None) -> str:
        """Horodatage UTC enregistré -> « 10/12 à 16:47 » à l'heure de Paris."""
        from zoneinfo import ZoneInfo

        if not value:
            return ""
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return str(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ZoneInfo("Europe/Paris")).strftime("%d/%m à %H:%M")

    TEMPLATES.env.filters["paris"] = paris

    fonts_dir = Path(__file__).resolve().parent.parent / "fonts"

    @app.get("/static/fonts/{name}")
    def font(name: str):
        from fastapi.responses import FileResponse

        f = fonts_dir / name
        if not name.endswith(".woff2") or "/" in name or not f.exists():
            raise HTTPException(404)
        return FileResponse(f, media_type="font/woff2", headers={"Cache-Control": "public, max-age=31536000"})

    def auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
        if not settings.dashboard_password:
            raise HTTPException(503, "DASHBOARD_PASSWORD n'est pas configuré.")
        ok_user = secrets.compare_digest(credentials.username.encode(), settings.dashboard_user.encode())
        ok_pwd = secrets.compare_digest(credentials.password.encode(), settings.dashboard_password.encode())
        if not (ok_user and ok_pwd):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": "Basic"})
        return credentials.username

    def is_running() -> bool:
        """Un passage est en cours s'il a démarré il y a moins de 45 min (sinon il a été interrompu)."""
        runs = db.list_runs(limit=1)
        if not runs or runs[0]["status"] != "running":
            return False
        started = datetime.fromisoformat(runs[0]["started_at"])
        return datetime.now(timezone.utc) - started < timedelta(minutes=45)

    def start_background_run() -> bool:
        def target():
            try:
                run_once(context_factory())
            except Exception:
                pass  # l'erreur est enregistrée dans le journal de l'exécution
        if is_running():
            return False
        threading.Thread(target=target, daemon=True).start()
        return True

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/api/run", status_code=202)
    def api_run(authorization: str = Header(default="")):
        if not settings.run_token or not secrets.compare_digest(authorization, f"Bearer {settings.run_token}"):
            raise HTTPException(401, "Jeton invalide")
        return {"started": start_background_run()}

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, user: str = Depends(auth)):
        pending = db.list_proposals(status=PENDING)
        run = db.latest_run()
        return TEMPLATES.TemplateResponse(request, "dashboard.html", {
            "pending": pending,
            "my_actions": sorted((p for k in ("owner_action", "tech_fix", "schema_markup", "internal_links",
                                              "article_draft", "authority_outreach", "conversion_test", "page_insert")
                                  for p in db.list_proposals(status="approved", kind=k, limit=20)), key=lambda p: -p["id"]),
            "tech": tech_crawl.summary(technical_seo.latest(db), for_agent=False),
            "relances": authority.follow_ups(db, date.today()),
            "run": run,
            "running": is_running(),
            "metrics": db.latest_metrics(),
            "costs": costs.summary(db, date.today()),
            "a_publier": publisher.pending_publish(db),
            "webflow_ok": settings.webflow_enabled,
            "publie": request.query_params.get("publie"),
            "noted": request.query_params.get("note"),
            "rated_today": {a: bool(report_feedback(db, a)) and report_feedback(db, a)[0]["date"] == date.today().isoformat()
                            for a in ("seo_analyst", "seo_director")},
            "counts": {
                "pending": len(pending),
                "blocking": sum(1 for p in pending if (p["compliance"] or {}).get("verdict") == "bloquant"),
                "approved_total": len(db.list_proposals(status=["approved", "applied"], limit=1000)),
            },
        })

    @app.get("/p/{pid}", response_class=HTMLResponse)
    def proposal(pid: int, request: Request, user: str = Depends(auth)):
        p = db.get_proposal(pid)
        if not p:
            raise HTTPException(404)
        parent = db.get_proposal(p["parent_id"]) if p["parent_id"] else None
        return TEMPLATES.TemplateResponse(request, "proposal.html", {
            "p": p, "parent": parent, "grille": {i: q for i, _, q in google_rules.GRILLE},
            "webflow_ok": settings.webflow_enabled, "api_codes": tech_api.API_CODES,
            "can_fix_legal": legal_reviewer_can_fix(p), "deonto": request.query_params.get("deonto"),
            "mcp_ok": _mcp().connected, "agent_running": webflow_agent._running})

    @app.post("/p/{pid}/relecteur")
    def reviewer_disagree(pid: int, regle_id: str = Form(...), commentaire: str = Form(...),
                          user: str = Depends(auth)):
        if not google_rules.disagree(db, pid, regle_id, commentaire, date.today().isoformat()):
            raise HTTPException(400, "Ligne introuvable ou commentaire vide.")
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.post("/p/{pid}/decision")
    async def decide(pid: int, request: Request, verdict: str = Form(...), comment: str = Form(""),
                     reponses: list[str] = Form([]), garder: list[int] = Form([]), groupe: int = Form(0),
                     user: str = Depends(auth)):
        if verdict not in ("approve", "revise", "reject"):
            raise HTTPException(400)
        if verdict == "revise" and not comment.strip():
            raise HTTPException(400, "Indique ce qu'il faut corriger.")
        if verdict != "reject" and reponses:
            content_strategist.save_answers(db, pid, reponses)
        if groupe:  # carte groupée : textes modifiés par Damien, lignes décochées écartées (avec sa raison)
            form = await request.form()
            fields = {k: str(v) for k, v in form.items()}
            if (db.get_proposal(pid) or {}).get("kind") == "internal_links":
                from ..agents import link_inserter
                link_inserter.apply_review(db, pid, set(garder), fields)
            else:
                tech_api.apply_review(db, pid, set(garder), fields, date.today().isoformat())
        cur = db.get_proposal(pid)
        if cur and cur["kind"] in ("conversion_test", "meta_update") and verdict == "approve" and cur["status"] == PENDING:
            form = await request.form()
            err = _apply_text_edits(cur, {k: str(v) for k, v in form.items()})
            if err:
                raise HTTPException(400, err)
        if cur and verdict == "approve" and cur["status"] == PENDING and \
                cur["kind"] in ("strategy_update", "owner_action", "content_brief", "article_draft",
                                "authority_outreach", "google_rules"):
            from .. import edits
            err = edits.apply(db, cur, await request.form())
            if err:
                raise HTTPException(400, err)
        if cur and cur["kind"] == "page_insert" and verdict == "approve" and cur["status"] == PENDING:
            from ..agents import page_insert
            page_insert.apply_review(db, pid, {k: str(v) for k, v in (await request.form()).items()})
        if cur and cur["kind"] == "schema_markup" and verdict == "approve" and cur["status"] == PENDING:
            form = await request.form()
            edited = str(form.get("jsonld_edit") or "").strip()
            if edited:
                edited = re.sub(r"^<script[^>]*>|</script>$", "", edited.strip(), flags=re.I).strip()
                try:
                    data = json.loads(edited)
                except ValueError as exc:
                    raise HTTPException(400, f"Ton JSON-LD modifié est illisible ({exc}). Corrige-le et revalide.")
                data = technical_seo._strip_forbidden(data)
                code = json.dumps(data, ensure_ascii=False, indent=2)
                if code != cur["payload"]["jsonld"]:
                    db.update_payload(pid, cur["payload"] | {"jsonld": code, "modifie_par_damien": True})
        p = db.decide(pid, verdict, comment.strip())
        if verdict == "revise" and p["kind"] == "strategy_update":  # le Director refait son plan tout de suite
            from ..agents import seo_director

            db.update_payload(pid, p["payload"] | {"correction_en_cours": _now()})
            threading.Thread(target=lambda: _safe(seo_director.revise_plan, context_factory(), p),
                             daemon=True).start()
            return RedirectResponse(f"/p/{pid}", status_code=303)
        if verdict == "approve":
            publisher.apply(db, settings, p)
            if p["kind"] == "schema_markup" and p["payload"].get("remplace_invalide") and _mcp().connected:
                _cleanup_in_background(pid)
            from ..agents import webflow_agent
            if p["kind"] in webflow_agent.KINDS and _mcp().connected:  # l'agent Webflow le fait à ta place
                db.update_payload(pid, db.get_proposal(pid)["payload"] | {"application_en_cours": _now()})
                webflow_agent.apply_in_background(_agent_context, pid)
        nxt = db.list_proposals(status=PENDING, limit=1)
        return RedirectResponse(f"/p/{nxt[0]['id']}" if nxt else "/", status_code=303)

    @app.post("/p/{pid}/fait")
    def owner_done(pid: int, user: str = Depends(auth)):
        p = db.get_proposal(pid)
        if p and p["kind"] == "authority_outreach":
            authority.mark_sent(db, pid, date.today().isoformat())
            return RedirectResponse("/", status_code=303)
        if p and p["kind"] in ("owner_action", "tech_fix", "schema_markup", "internal_links", "conversion_test",
                                  "page_insert") \
                and p["status"] == "approved":
            from ..db import now_iso
            db.set_status(pid, "applied", applied_at=now_iso(), apply_result=(
                "Fait. L'impact sera mesuré à J+14 et J+28 quand c'est mesurable." if p["kind"] == "owner_action"
                else "En test depuis aujourd'hui : mesure avant / après à J+28." if p["kind"] == "conversion_test"
                else "Fait selon toi : le contrôle technique de demain vérifie que c'est bien corrigé."))
        return RedirectResponse("/", status_code=303)

    @app.get("/p/{pid}/visuel/{index}")
    def visual(pid: int, index: int, download: int = 0, user: str = Depends(auth)):
        from fastapi.responses import Response

        p = db.get_proposal(pid)
        imgs = (p or {}).get("payload", {}).get("images", []) if p else []
        if not (0 <= index < len(imgs)) or not imgs[index].get("svg"):
            raise HTTPException(404)
        headers = {"Content-Disposition": f'attachment; filename="{imgs[index]["fichier"]}"'} if download else {}
        return Response(imgs[index]["svg"], media_type="image/svg+xml", headers=headers)

    @app.post("/p/{pid}/publie")
    def published(pid: int, url: str = Form(...), user: str = Depends(auth)):
        from ..agents import content_writer

        if not content_writer.mark_published(db, pid, url.strip()):
            raise HTTPException(400, "URL invalide ou article pas encore validé.")
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.post("/p/{pid}/variante/{index}")
    def choose_variant(pid: int, index: int, user: str = Depends(auth)):
        p = db.get_proposal(pid)
        if p and p["kind"] == "meta_update" and p["status"] == PENDING and 0 <= index < len(p["payload"].get("variantes", [])):
            db.update_payload(pid, technical_seo.select_variant(p["payload"], index))
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.get("/contenus", response_class=HTMLResponse)
    def contenus(request: Request, user: str = Depends(auth)):
        data = content_inventory.latest(db)
        return TEMPLATES.TemplateResponse(request, "contenus.html", {
            "inv": data["inventaire"], "mat": data["pages_par_matiere"], "gaps": content_inventory.ai_gaps(db),
            "budget": keywords.budget(db, settings, date.today()),
            "serp_budget": keywords.serp_budget(db, settings, date.today()),
            "dfs": bool(settings.dataforseo_login and settings.dataforseo_password),
        })

    @app.post("/p/{pid}/resultat")
    def outreach_result(pid: int, resultat: str = Form(...), url: str = Form(""), commentaire: str = Form(""),
                        user: str = Depends(auth)):
        if not authority.set_result(db, pid, resultat, url, commentaire):
            raise HTTPException(400)
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.get("/autorite", response_class=HTMLResponse)
    def authority_page(request: Request, user: str = Depends(auth)):
        reg = authority.register(db)
        return TEMPLATES.TemplateResponse(request, "autorite.html", {
            "a": authority.latest(db), "relances": authority.follow_ups(db, date.today()),
            "contacts": authority.contacts(db), "bilan": authority.track_record(db),
            "gsc_links": authority.gsc_links(db), "imported": request.query_params.get("import"),
            "registre": sorted(reg.items(), key=lambda x: x[1].get("contacte_le", ""), reverse=True),
            "bing": bool(settings.bing_api_key)})

    @app.get("/conversion", response_class=HTMLResponse)
    def conversion_page(request: Request, user: str = Depends(auth)):
        tests = [p for st in ("pending", "approved", "applied") for p in db.list_proposals(status=st, kind=conversion.KIND,
                                                                                           limit=30)]
        return TEMPLATES.TemplateResponse(request, "conversion.html", {
            "c": conversion.latest(db), "tests": tests, "today": date.today(),
            "learnings": list(reversed(conversion.learnings(db)))[:12],
            "clarity": bool(settings.clarity_api_token), "ga4": bool(settings.ga4_property_id),
            "clarity_url": (f"https://clarity.microsoft.com/projects/view/{settings.clarity_project_id}/impressions"
                            if settings.clarity_project_id else "https://clarity.microsoft.com/projects"),
            "jours_clarity": len(conversion.clarity_days(db)), "mcp_ok": _mcp().connected,
            "msg": request.query_params.get("msg"),
            "marquage": json.loads(db.get_kv("marquage_liens_calcom") or "{}")})

    @app.post("/conversion/marquer-liens")
    def tag_links(user: str = Depends(auth)):
        from urllib.parse import quote

        from ..agents import link_inserter
        if not _mcp().connected:
            return RedirectResponse("/conversion?msg=" + quote("Connecte d'abord l'agent Webflow (page Technique)."),
                                    status_code=303)
        lr = (conversion.latest(db).get("apres_clic") or {}).get("liens_reservation") or []
        todo = [x for x in lr if not x.get("ok") and x.get("a_marquer")]

        def run():
            try:
                link_inserter.tag_booking_links(_agent_context(), todo)
            except Exception as exc:
                db.set_kv(link_inserter.TAG_KEY, json.dumps({"erreur": str(exc)[:300]}))
        threading.Thread(target=run, daemon=True).start()
        return RedirectResponse("/conversion?msg=" + quote(
            "Marquage lancé : recharge dans une minute pour voir le résultat page par page."), status_code=303)

    @app.post("/autorite/liens")
    async def import_links(fichier: UploadFile = File(...), user: str = Depends(auth)):
        n = authority.import_gsc_links(db, await fichier.read(), date.today().isoformat())
        return RedirectResponse(f"/autorite?import={n}", status_code=303)

    @app.post("/concurrents/confirmer")
    def confirm_competitor(nom: str = Form(...), ok: str = Form("1"), user: str = Depends(auth)):
        from ..agents import competitor_watch

        competitor_watch.confirm_domain(db, nom, ok == "1")
        return RedirectResponse("/concurrents", status_code=303)

    @app.get("/concurrents", response_class=HTMLResponse)
    def competitors_page(request: Request, user: str = Depends(auth)):
        from ..agents import competitor_watch

        return TEMPLATES.TemplateResponse(request, "concurrents.html", {
            "w": competitor_watch.latest(db), "budget": keywords.rank_budget(db, settings, date.today()),
            "dfs": bool(settings.dataforseo_login and settings.dataforseo_password)})

    @app.get("/google", response_class=HTMLResponse)
    def google_page(request: Request, user: str = Depends(auth)):
        rules = google_rules.all_rules(db)
        families: dict[str, list] = {}
        for r in rules:
            families.setdefault(r["famille"], []).append(r)
        return TEMPLATES.TemplateResponse(request, "google.html", {
            "families": families, "n": len(rules), "watch": google_watch.latest(db),
            "grille": google_rules.GRILLE, "contestations": list(reversed(google_rules.disagreements(db)))[:20],
            "calibrage": google_rules.calibration(db), "base": google_rules.baseline(db)})

    @app.get("/technique", response_class=HTMLResponse)
    def technique(request: Request, user: str = Depends(auth)):
        snap = technical_seo.latest(db)
        return TEMPLATES.TemplateResponse(request, "technique.html", {
            "t": tech_crawl.summary(snap, for_agent=False),
            "pages": sorted((snap or {}).get("pages", {}).items()),
            "open_fixes": db.list_proposals(status=[PENDING, "approved"], kind="tech_fix", limit=50),
            "webflow_ok": settings.webflow_enabled, "api_codes": tech_api.API_CODES,
            "msg": request.query_params.get("msg"), "mcp_ok": _mcp().connected,
            "agent_codes": webflow_agent.AGENT_CODES, "other_routes": webflow_agent.OTHER_ROUTES,
            "tag_codes": tech_api.TAG_CODES, "agent_running": webflow_agent._running,
            "compression": image_compress.state(db), "a_compresser": image_compress.candidates(snap),
            "redimension": json.loads(db.get_kv(image_compress.RESIZE_KEY) or "{}"),
            "manual_steps": lambda g: webflow_agent.manual_steps(snap, g["code"], g["pages"]),
            "open_by_code": {p["payload"].get("code"): p for p in
                             db.list_proposals(status=[PENDING, "approved", "needs_revision"], kind="tech_fix", limit=200)},
        })

    @app.post("/technique/redimensionner-images")
    def resize_images(je_comprends: str = Form(""), user: str = Depends(auth)):
        from urllib.parse import quote

        import httpx

        if not _mcp().connected:
            return RedirectResponse("/technique?msg=" + quote("Connecte d'abord l'agent Webflow."), status_code=303)
        if je_comprends != "oui":
            return RedirectResponse("/technique?msg=" + quote("Coche d'abord la case pour confirmer."), status_code=303)
        http = getattr(app.state, "image_http", None) or httpx.Client()
        image_compress.resize_in_background(db, _mcp(), http, settings.webflow_site_id, technical_seo.latest(db))
        return RedirectResponse("/technique?msg=" + quote(
            "Redimensionnement lancé : recharge la page dans une minute pour voir le résultat image par image.")
            + "#images", status_code=303)

    @app.post("/technique/compresser-images")
    def compress_images(je_comprends: str = Form(""), user: str = Depends(auth)):
        from urllib.parse import quote

        if not _mcp().connected:
            return RedirectResponse("/technique?msg=" + quote("Connecte d'abord l'agent Webflow."), status_code=303)
        if je_comprends != "oui":
            return RedirectResponse("/technique?msg=" + quote(
                "Coche d'abord la case : la compression remplace les fichiers, sans retour en arrière."),
                status_code=303)
        mcp = _mcp()
        try:
            ok, msg = image_compress.start(db, mcp, settings.webflow_site_id, technical_seo.latest(db))
        except Exception as exc:
            ok, msg = False, f"Compression impossible : {str(exc)[:200]}"
        if ok:
            image_compress.poll_in_background(db, mcp, settings.webflow_site_id)
        return RedirectResponse("/technique?msg=" + quote(msg) + "#images", status_code=303)

    def _apply_text_edits(p: dict, form: dict) -> str:
        """Textes retouchés par Damien avant validation (test de conversion, title / meta). Renvoie une erreur ou ""."""
        d = p["payload"]
        if p["kind"] == "conversion_test":
            v = (form.get("texte_nouveau_edit") or "").strip()
            if v and v != d.get("texte_nouveau"):
                bad = conversion.guard({"texte_nouveau": v}, "", get_profile(db))
                if bad:
                    return f"Texte refusé : {bad}. Corrige-le et revalide."
                db.update_payload(p["id"], d | {"texte_nouveau": v, "modifie_par_damien": {
                    "texte_nouveau": {"ia": d.get("texte_nouveau", ""), "damien": v}}})
                from .. import edits
                edits._log(db, p, {"texte_nouveau": {"ia": d.get("texte_nouveau", ""), "damien": v}})
        elif p["kind"] == "meta_update":
            changed = {}
            for f, name in (("title", "title_edit"), ("meta_description", "meta_edit")):
                v = (form.get(name) or "").strip()
                if v and v != d.get(f):
                    changed[f] = {"ia": d.get(f, ""), "damien": v}
                    d = d | {f: v}
            if changed:
                db.update_payload(p["id"], d | {"modifie_par_damien": changed})
                from .. import edits
                edits._log(db, p, changed)
        return ""

    def _cleanup_in_background(pid: int):
        from ..agents import embed_cleanup

        def run():
            ctx = _agent_context()
            p = db.get_proposal(pid)
            try:
                msg = embed_cleanup.clean(ctx, p["payload"]["url"])
            except Exception as exc:
                msg = f"Nettoyage de l'ancien JSON-LD impossible : {str(exc)[:200]}"
            p = db.get_proposal(pid)
            db.update_payload(pid, p["payload"] | {"nettoyage": msg})
        threading.Thread(target=run, daemon=True).start()

    @app.post("/technique/jsonld-invalide")
    def jsonld_fix(user: str = Depends(auth)):
        from urllib.parse import quote

        snap = technical_seo.latest(db) or {}
        urls = [i["url"] for i in snap.get("issues", []) if i["code"] == "jsonld_invalide"][:3]

        def run():
            ctx = context_factory()
            for u in urls:
                try:
                    technical_seo.propose_schema(ctx, u, replace_invalid=True)
                except Exception as exc:
                    ctx.log(f"JSON-LD de remplacement {u} : {str(exc)[:150]}")
        threading.Thread(target=run, daemon=True).start()
        return RedirectResponse("/technique?msg=" + quote(
            "Je rédige un JSON-LD valide pour remplacer le bloc illisible : la proposition arrive dans ta file de "
            "validation d'ici une minute. Tu pourras le modifier avant de valider."), status_code=303)

    @app.post("/technique/ajout/{code}")
    def addition_for_problem(code: str, user: str = Depends(auth)):
        from urllib.parse import quote

        from ..agents import page_insert
        if code not in page_insert.CTA_CODES + page_insert.SECTION_CODES:
            raise HTTPException(404)
        mode = "cta" if code in page_insert.CTA_CODES else "section"
        snap = technical_seo.latest(db) or {}
        urls = [i["url"] for i in snap.get("issues", []) if i["code"] == code][:3]

        def run():
            ctx = context_factory()
            for u in urls:
                try:
                    page_insert.propose(ctx, u, mode)
                except Exception as exc:
                    ctx.log(f"Ajout {mode} sur {u} : {str(exc)[:150]}")
        threading.Thread(target=run, daemon=True).start()
        return RedirectResponse("/technique?msg=" + quote(
            f"Je prépare {'le bouton de réservation' if mode == 'cta' else 'la section à ajouter'} "
            f"({len(urls)} page(s)) : relu par le Legal Reviewer, il arrive dans ta file de validation d'ici une "
            "minute ou deux. Tu pourras tout modifier avant de valider."), status_code=303)

    @app.post("/technique/liens/{code}")
    def links_for_problem(code: str, user: str = Depends(auth)):
        from urllib.parse import quote

        if code not in technical_seo.LINK_CODES:
            raise HTTPException(404)

        def run():
            ctx = context_factory()
            try:
                n = technical_seo.propose_links_for(ctx, code)
                ctx.log(f"Liens internes ({code}) : {n} proposition(s)")
            except Exception as exc:
                ctx.log(f"Liens internes ({code}) : {str(exc)[:150]}")
        threading.Thread(target=run, daemon=True).start()
        return RedirectResponse("/technique?msg=" + quote(
            "Je prépare les propositions de liens : elles arrivent dans ta file de validation d'ici une minute "
            "ou deux. Tu pourras modifier chaque phrase avant de valider."), status_code=303)

    @app.post("/technique/agent/{code}")
    def tech_fix_with_agent(code: str, user: str = Depends(auth)):
        from urllib.parse import quote

        if not _mcp().connected:
            return RedirectResponse("/technique?msg=" + quote("Connecte d'abord l'agent Webflow."), status_code=303)
        try:
            pid, msg = webflow_agent.fix_with_agent(_agent_context(), code)
        except Exception as exc:  # jamais une page d'erreur : on dit ce qui coince
            return RedirectResponse("/technique?msg=" + quote(f"L'agent n'a pas pu démarrer : {str(exc)[:200]}"),
                                    status_code=303)
        if pid is None:
            return RedirectResponse("/technique?msg=" + quote(msg), status_code=303)
        if msg != "L'agent est déjà dessus.":
            webflow_agent.apply_in_background(_agent_context, pid)
        return RedirectResponse(f"/p/{pid}#agent-webflow", status_code=303)

    @app.post("/technique/corriger-api")
    def tech_via_api(user: str = Depends(auth)):
        from urllib.parse import quote

        pid, msg = tech_api.convert_now(context_factory())
        return RedirectResponse(f"/p/{pid}" if pid else "/technique?msg=" + quote(msg), status_code=303)

    @app.post("/p/{pid}/deontologie")
    async def legal_fix(pid: int, request: Request, user: str = Depends(auth)):
        from urllib.parse import quote

        from ..agents import legal_reviewer

        p = db.get_proposal(pid)
        if not p or not legal_reviewer.can_fix(p):
            raise HTTPException(400, "Rien à corriger sur cette carte.")
        form = await request.form()
        checked = {int(v) for v in form.getlist("appliquer") if str(v).isdigit()}
        choices = {i: {"appliquer": i in checked, "texte": str(form.get(f"texte_{i}") or ""),
                       "raison": str(form.get(f"raison_{i}") or "")}
                   for i in range(len(p["compliance"].get("problemes", [])))}
        msg = legal_reviewer.apply_choices(context_factory(), p, choices, date.today().isoformat())
        return RedirectResponse(f"/p/{pid}?deonto=" + quote(msg) + "#deontologie", status_code=303)

    @app.post("/p/{pid}/retry")
    def retry(pid: int, user: str = Depends(auth)):
        p = db.get_proposal(pid)
        if p and p["status"] == "apply_failed":
            publisher.apply(db, settings, p)
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.get("/seance-webflow", response_class=HTMLResponse)
    def webflow_session(request: Request, user: str = Depends(auth)):
        from fastapi.responses import PlainTextResponse

        text = publisher.session_brief(db, settings.webflow_site_id) or "Aucune action Webflow en attente."
        return PlainTextResponse(text)

    # ---- Connexion au MCP Webflow (modifie le contenu des pages) ----
    app.state.mcp_http = None  # les tests y mettent un faux serveur Webflow

    def _mcp():
        from ..sources.webflow_mcp import WebflowMCP
        return WebflowMCP(db, http=app.state.mcp_http)

    @app.get("/webflow/mcp/connecter")
    def mcp_connect(user: str = Depends(auth)):
        from urllib.parse import quote

        from ..sources.webflow_mcp import WebflowMCPError
        try:
            return RedirectResponse(_mcp().authorize_url(settings.public_url + "/webflow/mcp/retour"), status_code=303)
        except (WebflowMCPError, Exception) as exc:
            return RedirectResponse("/technique?msg=" + quote(f"Connexion Webflow impossible : {exc}"), status_code=303)

    @app.get("/webflow/mcp/retour")
    def mcp_callback(code: str = "", state: str = "", error: str = "", user: str = Depends(auth)):
        from urllib.parse import quote

        from ..sources.webflow_mcp import WebflowMCPError
        if error or not code:
            return RedirectResponse("/technique?msg=" + quote(f"Autorisation Webflow refusée ({error or 'pas de code'})."),
                                    status_code=303)
        try:
            _mcp().finish_authorization(code, state)
            mcp = _mcp()
            n = len(mcp.list_tools())
            msg = f"Webflow connecté : l'agent peut maintenant appliquer tes cartes validées ({n} outils disponibles)."
        except (WebflowMCPError, Exception) as exc:
            msg = f"Connexion Webflow impossible : {exc}"
        return RedirectResponse("/technique?msg=" + quote(msg), status_code=303)

    @app.post("/webflow/mcp/deconnecter")
    def mcp_disconnect(user: str = Depends(auth)):
        _mcp().disconnect()
        return RedirectResponse("/technique?msg=Webflow+d%C3%A9connect%C3%A9.", status_code=303)

    @app.post("/p/{pid}/valider-agent")
    async def approve_with_agent(pid: int, request: Request, user: str = Depends(auth)):
        """Action du Director : (valider avec les étapes retouchées puis) la faire faire par l'agent Webflow."""
        from .. import edits
        from ..agents import webflow_agent

        p = db.get_proposal(pid)
        if not p or p["kind"] not in webflow_agent.ON_DEMAND or not _mcp().connected:
            return RedirectResponse(f"/p/{pid}", status_code=303)
        if p["status"] == PENDING:
            err = edits.apply(db, p, await request.form())
            if err:
                raise HTTPException(400, err)
            p = db.decide(pid, "approve", "")
            publisher.apply(db, settings, p)
        if p["status"] == "approved":
            db.update_payload(pid, db.get_proposal(pid)["payload"] | {"application_en_cours": _now()})
            webflow_agent.apply_in_background(_agent_context, pid)
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.get("/plan-courant")
    def current_plan(user: str = Depends(auth)):
        open_ = db.list_proposals(status=[PENDING, "needs_revision"], kind="strategy_update", limit=1)
        return RedirectResponse(f"/p/{open_[0]['id']}" if open_ else "/", status_code=303)

    @app.post("/p/{pid}/relire-google")
    def reread_google(pid: int, user: str = Depends(auth)):
        """Carte « Règles Google » : relire l'annonce entière, point par point, et proposer les actions site."""
        from .. import google_watch

        p = db.get_proposal(pid)
        if not p or p["kind"] != "google_rules":
            return RedirectResponse(f"/p/{pid}", status_code=303)
        db.update_payload(pid, p["payload"] | {"relecture_en_cours": _now()})

        def run():
            try:
                msg = google_watch.reread(context_factory(), pid)
            except Exception as exc:  # noqa: BLE001
                msg = f"Relecture impossible : {str(exc)[:200]}"
            d = db.get_proposal(pid)["payload"]
            d.pop("relecture_en_cours", None)
            db.update_payload(pid, d | {"relecture": msg})
        threading.Thread(target=run, daemon=True).start()
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.post("/p/{pid}/appliquer-webflow")
    def apply_with_agent(pid: int, user: str = Depends(auth)):
        from ..agents import webflow_agent

        p = db.get_proposal(pid)
        if p and p["kind"] in webflow_agent.KINDS + webflow_agent.ON_DEMAND and p["status"] == "approved" \
                and _mcp().connected:
            db.update_payload(pid, p["payload"] | {"application_en_cours": _now()})
            webflow_agent.apply_in_background(_agent_context, pid)
        return RedirectResponse(f"/p/{pid}", status_code=303)

    def _now():
        from ..db import now_iso
        return now_iso()

    def _safe(fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - réessayé au prochain passage des agents
            import logging
            logging.getLogger(__name__).warning("Tâche en arrière-plan en échec : %s", exc)

    def _agent_context():
        ctx = context_factory()
        if ctx.webflow_mcp is None:
            ctx.webflow_mcp = _mcp()
        return ctx

    @app.post("/webflow/publier")
    def webflow_publish(user: str = Depends(auth)):
        from urllib.parse import quote

        msg = publisher.publish(db, settings)
        return RedirectResponse("/?publie=" + quote(msg), status_code=303)

    @app.post("/lancer")
    def launch(user: str = Depends(auth)):
        start_background_run()
        return RedirectResponse("/", status_code=303)

    @app.get("/historique", response_class=HTMLResponse)
    def history(request: Request, user: str = Depends(auth)):
        items = [p for p in db.list_proposals(limit=300) if p["status"] != PENDING]
        return TEMPLATES.TemplateResponse(request, "history.html", {"items": items, "runs": db.list_runs(limit=20),
                                                                     "costs": costs.summary(db, date.today())})

    @app.get("/equipe", response_class=HTMLResponse)
    def team(request: Request, user: str = Depends(auth)):
        all_p = db.list_proposals(limit=1000)
        stats = {k: {"total": 0, "approved": 0, "rejected": 0} for k, _, _ in AGENTS}
        for p in all_p:
            s = stats.setdefault(p["agent"], {"total": 0, "approved": 0, "rejected": 0})
            s["total"] += 1
            s["approved"] += p["status"] in ("approved", "applied")
            s["rejected"] += p["status"] == "rejected"
        return TEMPLATES.TemplateResponse(request, "team.html", {"agents": AGENTS, "stats": stats, "fiches": FICHES,
                                                                 "feedback": db.recent_feedback(limit=20)})

    @app.get("/equipe/{agent}", response_class=HTMLResponse)
    def agent_page(agent: str, request: Request, user: str = Depends(auth)):
        if agent not in FICHES:
            raise HTTPException(404)
        name = AGENT_NAMES[agent]
        custom = db.get_kv(f"prompt:{agent}")
        return TEMPLATES.TemplateResponse(request, "agent.html", {
            "key": agent, "name": name, "fiche": FICHES[agent], "prompt": custom or load_prompt(agent),
            "customised": bool(custom), "saved": request.query_params.get("ok"),
            "recent": [p for p in db.list_proposals(limit=300) if p["agent"] == agent][:10],
            "feedback": db.recent_feedback(agent=agent, limit=10),
        })

    @app.post("/equipe/{agent}")
    def save_agent(agent: str, prompt: str = Form(""), action: str = Form("save"), user: str = Depends(auth)):
        if agent not in FICHES:
            raise HTTPException(404)
        if action == "reset" or not prompt.strip():
            db.delete_kv(f"prompt:{agent}")
        else:
            db.set_kv(f"prompt:{agent}", prompt.replace("\r\n", "\n"))
        return RedirectResponse(f"/equipe/{agent}?ok=1", status_code=303)

    @app.get("/rendez-vous", response_class=HTMLResponse)
    def rendez_vous(request: Request, user: str = Depends(auth)):
        prof = get_profile(db)
        today = date.today()
        return TEMPLATES.TemplateResponse(request, "leads.html", {
            "rdv": leads.list_all(db), "sources": leads.SOURCES, "canaux": leads.CANAUX, "statuts": leads.STATUTS,
            "raisons": leads.RAISONS,
            "s": leads.summary(db, today, objectives(prof)["analyses_offertes_necessaires_par_mois"]),
            "today": today.isoformat(),
        })

    @app.post("/rendez-vous")
    def add_rendez_vous(
        day: str = Form(...), source: str = Form(...), canal: str = Form("cal.com"), matiere: str = Form(""),
        ville: str = Form(""), statut: str = Form("a_venir"), note: str = Form(""), montant: str = Form(""),
        user: str = Depends(auth),
    ):
        leads.add(db, day=day, source=source, canal=canal, matiere=matiere, ville=ville, statut=statut, note=note,
                  montant=leads.parse_montant(montant))
        return RedirectResponse("/rendez-vous", status_code=303)

    @app.post("/rendez-vous/{rdv_id}")
    def update_rendez_vous(rdv_id: int, statut: str = Form(""), source: str = Form(""), montant: str = Form(None),
                           raison: str = Form(""), user: str = Depends(auth)):
        value = None if montant is None else (leads.parse_montant(montant) or 0.0)
        leads.set_status(db, rdv_id, statut or None, source or None, value, raison or None)
        return RedirectResponse("/rendez-vous", status_code=303)

    @app.post("/retour/{agent}")
    def rate_report(agent: str, utile: str = Form(...), commentaire: str = Form(""), user: str = Depends(auth)):
        if agent not in ("seo_analyst", "seo_director"):
            raise HTTPException(404)
        add_report_feedback(db, agent, date.today().isoformat(), utile == "oui", commentaire)
        return RedirectResponse(f"/?note={agent}#{agent}", status_code=303)

    @app.get("/visibilite-ia", response_class=HTMLResponse)
    def ai_page(request: Request, user: str = Depends(auth)):
        rows = ai_visibility.latest_rows(db)
        questions: dict = {}
        for r in rows:
            q = questions.setdefault(r["question"], {"famille": r["famille"], "ia": {}})
            cited = bool(r["score"] and r["score"]["cite"])
            prev = q["ia"].get(r["engine"])
            q["ia"][r["engine"]] = "erreur" if r["erreur"] and prev is None else (
                "cite" if cited or prev == "cite" else "absent")
        engines = sorted({r["engine"] for r in rows})
        return TEMPLATES.TemplateResponse(request, "ai.html", {
            "s": ai_visibility.summary(db), "questions": questions, "engines": engines,
            "gia": extras.latest(db).get("hebdomadaire", {}).get("ia_google"),
            "prompts": "\n".join(f"{f} | {q}" for f, q in ai_visibility.get_prompts(db)),
            "articles": ai_visibility.article_questions(db, date.today()),
            "saved": request.query_params.get("ok"),
        })

    @app.post("/visibilite-ia")
    def save_ai_prompts(prompts: str = Form(...), user: str = Depends(auth)):
        import json as _json

        parsed = ai_visibility.parse_prompts(prompts)
        if parsed:
            db.set_kv(ai_visibility.PROMPTS_KEY, _json.dumps(parsed, ensure_ascii=False))
        return RedirectResponse("/visibilite-ia?ok=1", status_code=303)

    @app.get("/agence", response_class=HTMLResponse)
    def agency(request: Request, user: str = Depends(auth)):
        prof = get_profile(db)
        return TEMPLATES.TemplateResponse(request, "agency.html", {
            "p": prof, "obj": objectives(prof), "saved": request.query_params.get("ok"),
            "plan": db.get_kv("seo_plan"), "plan_date": db.get_kv("seo_plan_validated_at"),
        })

    @app.post("/agence")
    def save_agency(
        capacite_mensuelle: int = Form(...), taux_conversion: float = Form(...), panier: str = Form(""),
        places_annoncees: str = Form(""), creneaux_pris: str = Form(""), conversions: str = Form(""),
        concurrents: str = Form(""), sites_concurrents: str = Form(""), requetes_cles: str = Form(""), visibilite_ia: str = Form(""), temps_quotidien_min: int = Form(15),
        articles_par_semaine: int = Form(2), notes: str = Form(""), user: str = Depends(auth),
    ):
        lines = lambda t: [x.strip() for x in t.splitlines() if x.strip()]  # noqa: E731
        save_profile(db, {
            "capacite_mensuelle": capacite_mensuelle,
            "taux_conversion": taux_conversion / 100 if taux_conversion > 1 else taux_conversion,
            "panier": panier.strip(), "places_annoncees": places_annoncees.strip(),
            "creneaux_pris": lines(creneaux_pris), "conversions": conversions.strip(),
            "concurrents": lines(concurrents), "requetes_cles": lines(requetes_cles),
            "sites_concurrents": [u for u in lines(sites_concurrents) if u.startswith("http")][:8], "visibilite_ia": bool(visibilite_ia),
            "temps_quotidien_min": temps_quotidien_min, "notes": notes.strip(),
            "articles_par_semaine": max(0, min(articles_par_semaine, 7)),
        })
        return RedirectResponse("/agence?ok=1", status_code=303)

    @app.get("/guide", response_class=HTMLResponse)
    def guide(request: Request, user: str = Depends(auth)):
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": db.editorial_guide(), "saved": False})

    @app.post("/guide", response_class=HTMLResponse)
    def save_guide(request: Request, guide: str = Form(...), user: str = Depends(auth)):
        db.set_kv("editorial_guide", guide)
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": guide, "saved": True})

    return app

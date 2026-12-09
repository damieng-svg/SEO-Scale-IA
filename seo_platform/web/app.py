"""Tableau de bord de validation (FastAPI + Jinja2)."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from .. import publisher
from ..agents.base import load_prompt
from ..config import Settings, load_settings
from ..db import PENDING, Database
from ..runner import build_context, run_once

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

AGENTS = [
    ("seo_director", "SEO Director", "Coordonne l'équipe, fixe les priorités et rédige ton rapport du matin."),
    ("seo_analyst", "SEO Analyst", "Analyse la Search Console : positions, CTR, requêtes en recul, opportunités."),
    ("technical_seo", "Technical SEO", "Titles, metas, audit des pages et problèmes techniques."),
    ("content_strategist", "Content Strategist", "Mots-clés, cocons sémantiques et briefs de contenus."),
    ("content_writer", "Content Writer", "Rédige les articles à partir des briefs que tu valides."),
    ("legal_reviewer", "Legal Reviewer", "Contrôle chaque contenu au regard du RIN et des règles de publicité."),
]

# Fiche de poste de chaque agent : quand il travaille, ce qu'il lit, ce qu'il produit, ce que tu fais.
FICHES = {
    "seo_director": {
        "quand": "Chaque matin, en dernier, une fois que les autres ont fini.",
        "lit": "Le travail de la nuit, les chiffres Search Console, l'analyse du SEO Analyst, la file de validation.",
        "produit": "Le rapport du jour en haut du tableau de bord : résumé, alertes, 3 priorités, tes décisions.",
        "toi": "Tu lis le rapport (2 minutes). Rien à valider : il oriente ta journée.",
        "limites": "Il ne crée pas de propositions lui-même.",
    },
    "seo_analyst": {
        "quand": "Chaque matin, en premier.",
        "lit": "Search Console : 28 derniers jours comparés aux 28 précédents, par requête et par page.",
        "produit": "3 à 6 enseignements chiffrés (requêtes en position 4-20, CTR anormalement bas, reculs, cannibalisation).",
        "toi": "Tu lis ses enseignements sur le tableau de bord. Ils alimentent les autres agents.",
        "limites": "Les requêtes de marque (SEO Scale, Valérie Cama…) sont exclues des opportunités.",
    },
    "technical_seo": {
        "quand": "Chaque matin (titles/metas) et chaque lundi (audit des pages du sitemap).",
        "lit": "Les pages au CTR anormalement bas d'après la Search Console, leur title, meta et H1 actuels.",
        "produit": "Au plus 2 propositions de title + meta par jour ; le lundi, les problèmes techniques importants.",
        "toi": "Tu valides : le title et la meta sont modifiés dans Webflow (tu publies le site toi-même).",
        "limites": "Il ne repropose pas une page déjà traitée depuis moins de 30 jours.",
    },
    "content_strategist": {
        "quand": "Chaque lundi, ou dès qu'il n'y a plus de brief en attente.",
        "lit": "Les requêtes Search Console, les pages existantes du site, les briefs déjà faits.",
        "produit": "Jusqu'à 3 briefs : mot-clé, intention, angle, plan, maillage interne, justification.",
        "toi": "Tu valides le sujet et l'angle. Le Content Writer rédige l'article le lendemain.",
        "limites": "Il ne repropose pas un mot-clé déjà en cours ou refusé depuis moins de 30 jours.",
    },
    "content_writer": {
        "quand": "Chaque matin, s'il y a des briefs validés (2 articles par jour au maximum).",
        "lit": "Le brief validé, la page existante s'il s'agit d'une mise à jour, tes retours précédents.",
        "produit": "Un article complet (1 500 à 2 500 mots) avec meta, FAQ, sources et points à vérifier.",
        "toi": "Tu relis : valider, demander une correction (il réécrit selon ton commentaire) ou refuser.",
        "limites": "Le blog étant en pages statiques, tu colles le HTML validé dans Webflow.",
    },
    "legal_reviewer": {
        "quand": "Automatiquement, sur chaque title/meta et chaque article avant qu'il t'arrive.",
        "lit": "Le contenu proposé.",
        "produit": "Un verdict (conforme, à corriger, bloquant) et les passages problématiques avec une correction.",
        "toi": "Tu tranches : son avis est affiché sur chaque proposition, il ne bloque rien seul.",
        "limites": "Il signale « à vérifier » quand il n'est pas sûr d'un article du RIN : ce n'est pas un avis juridique.",
    },
}
AGENT_NAMES = {k: n for k, n, _ in AGENTS}
KIND_LABELS = {
    "meta_update": "Title / meta",
    "content_brief": "Brief de contenu",
    "article_draft": "Article",
    "tech_fix": "Correction technique",
}
STATUS_LABELS = {
    "pending": "À valider",
    "approved": "Validé",
    "needs_revision": "Correction demandée",
    "rejected": "Refusé",
    "applied": "Appliqué",
    "apply_failed": "Échec d'application",
    "superseded": "Remplacé",
}


def create_app(settings: Settings | None = None, db: Database | None = None, context_factory=None) -> FastAPI:
    settings = settings or load_settings()
    db = db or Database(settings.database_path)
    context_factory = context_factory or (lambda: build_context(settings, db))
    app = FastAPI(title="SEO Scale IA", docs_url=None, redoc_url=None)
    security = HTTPBasic()

    TEMPLATES.env.globals.update(agent_names=AGENT_NAMES, kind_labels=KIND_LABELS, status_labels=STATUS_LABELS)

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
            "run": run,
            "running": is_running(),
            "metrics": db.latest_metrics(),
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
        return TEMPLATES.TemplateResponse(request, "proposal.html", {"p": p, "parent": parent})

    @app.post("/p/{pid}/decision")
    def decide(pid: int, verdict: str = Form(...), comment: str = Form(""), user: str = Depends(auth)):
        if verdict not in ("approve", "revise", "reject"):
            raise HTTPException(400)
        if verdict == "revise" and not comment.strip():
            raise HTTPException(400, "Indique ce qu'il faut corriger.")
        p = db.decide(pid, verdict, comment.strip())
        if verdict == "approve":
            publisher.apply(db, settings, p)
        nxt = db.list_proposals(status=PENDING, limit=1)
        return RedirectResponse(f"/p/{nxt[0]['id']}" if nxt else "/", status_code=303)

    @app.post("/p/{pid}/retry")
    def retry(pid: int, user: str = Depends(auth)):
        p = db.get_proposal(pid)
        if p and p["status"] == "apply_failed":
            publisher.apply(db, settings, p)
        return RedirectResponse(f"/p/{pid}", status_code=303)

    @app.post("/lancer")
    def launch(user: str = Depends(auth)):
        start_background_run()
        return RedirectResponse("/", status_code=303)

    @app.get("/historique", response_class=HTMLResponse)
    def history(request: Request, user: str = Depends(auth)):
        items = [p for p in db.list_proposals(limit=300) if p["status"] != PENDING]
        return TEMPLATES.TemplateResponse(request, "history.html", {"items": items, "runs": db.list_runs(limit=20)})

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

    @app.get("/guide", response_class=HTMLResponse)
    def guide(request: Request, user: str = Depends(auth)):
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": db.editorial_guide(), "saved": False})

    @app.post("/guide", response_class=HTMLResponse)
    def save_guide(request: Request, guide: str = Form(...), user: str = Depends(auth)):
        db.set_kv("editorial_guide", guide)
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": guide, "saved": True})

    return app

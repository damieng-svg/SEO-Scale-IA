"""Tableau de bord de validation (FastAPI + Jinja2)."""
from __future__ import annotations

import secrets
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from .. import publisher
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

    def start_background_run() -> bool:
        def target():
            try:
                run_once(context_factory())
            except Exception:
                pass  # l'erreur est enregistrée dans le journal de l'exécution
        if any(r["status"] == "running" for r in db.list_runs(limit=1)):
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
        runs = db.list_runs(limit=1)
        return TEMPLATES.TemplateResponse(request, "dashboard.html", {
            "pending": pending,
            "run": run,
            "running": bool(runs and runs[0]["status"] == "running"),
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
        return TEMPLATES.TemplateResponse(request, "team.html", {"agents": AGENTS, "stats": stats,
                                                                 "feedback": db.recent_feedback(limit=20)})

    @app.get("/guide", response_class=HTMLResponse)
    def guide(request: Request, user: str = Depends(auth)):
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": db.editorial_guide(), "saved": False})

    @app.post("/guide", response_class=HTMLResponse)
    def save_guide(request: Request, guide: str = Form(...), user: str = Depends(auth)):
        db.set_kv("editorial_guide", guide)
        return TEMPLATES.TemplateResponse(request, "guide.html", {"guide": guide, "saved": True})

    return app

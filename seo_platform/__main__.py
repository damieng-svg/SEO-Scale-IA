"""Ligne de commande.

    python -m seo_platform run     # une journée de travail des agents
    python -m seo_platform serve   # tableau de bord (http://localhost:8000)
    python -m seo_platform demo    # tableau de bord avec des données fictives, sans aucune clé
"""
from __future__ import annotations

import argparse
import json
import os

from .config import load_settings
from .db import Database


def main() -> None:
    parser = argparse.ArgumentParser(prog="seo_platform")
    parser.add_argument("command", choices=["run", "serve", "demo"])
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    settings = load_settings()

    if args.command == "run":
        from .runner import build_context, run_once

        db = Database(settings.database_path)
        result = run_once(build_context(settings, db))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    import uvicorn

    from .web.app import create_app

    if args.command == "serve":
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return

    # demo
    from .demo import DEMO_ENGINES, FakeLLM, FakeSearchConsole, FakeSite
    from .runner import build_context, run_once

    settings.database_path = "data/demo.db"
    settings.dashboard_password = settings.dashboard_password or "demo"
    settings.webflow_token = ""
    db = Database(settings.database_path)

    def factory():
        return build_context(settings, db, llm=FakeLLM(), gsc=FakeSearchConsole(), site=FakeSite(),
                             ai_engines=DEMO_ENGINES)

    if db.latest_run() is None:
        run_once(factory())
        # On valide le premier brief pour montrer le Content Writer et le Legal Reviewer en action
        briefs = db.list_proposals(status="pending", kind="content_brief")
        if briefs:
            db.decide(briefs[-1]["id"], "approve", "Bon angle, insiste sur le coût par dossier signé.")
        result = run_once(factory())
        result["demo"] = True
        db.finish_run(db.latest_run()["id"], "ok", result)
    print(f"Démo sur http://localhost:{args.port}  (identifiant : {settings.dashboard_user} / mot de passe : "
          f"{settings.dashboard_password})")
    uvicorn.run(create_app(settings, db, context_factory=factory), host=args.host, port=args.port)


if __name__ == "__main__":
    main()

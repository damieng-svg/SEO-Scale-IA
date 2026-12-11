"""Contexte partagé par les agents."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..config import Settings
from ..db import Database
from ..llm import LLM
from ..sources.gsc import SearchConsole
from ..sources.site import SiteReader

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def report_feedback(db: Database, agent: str) -> list[dict]:
    import json

    raw = db.get_kv(f"report_feedback:{agent}")
    return json.loads(raw) if raw else []


def add_report_feedback(db: Database, agent: str, day: str, utile: bool, commentaire: str) -> None:
    import json

    items = [{"date": day, "utile": utile, "commentaire": commentaire.strip()}] + report_feedback(db, agent)
    db.set_kv(f"report_feedback:{agent}", json.dumps(items[:30], ensure_ascii=False))


@dataclass
class Context:
    settings: Settings
    db: Database
    llm: LLM
    site: SiteReader
    gsc: SearchConsole | None = None
    ai_engines: list = field(default_factory=list)  # IA interrogées pour le suivi de visibilité
    bing: object | None = None      # Bing Webmaster Tools
    calcom: object | None = None    # réservations cal.com
    ga4: object | None = None       # Google Analytics 4
    clarity: object | None = None   # Microsoft Clarity (comportement sur les pages)
    webflow_mcp: object | None = None  # serveur MCP Webflow (modifie le contenu des pages, après autorisation)
    pagespeed: object | None = None  # PageSpeed Insights (Core Web Vitals)
    second_reviewer: object | None = None  # deuxième avis sur les articles (Gemini)
    dataforseo: object | None = None  # volumes de recherche (budget plafonné)
    google_feeds: object | None = None  # lecture des flux de Google pour la veille (fonction url -> texte)
    run_id: int | None = None
    today: date = field(default_factory=date.today)

    def log(self, message: str) -> None:
        if self.run_id is not None:
            self.db.log_run(self.run_id, message)

    def agent_prompt(self, name: str) -> str:
        """Consignes d'un agent : version modifiée par Damien dans le tableau de bord, sinon version d'origine."""
        return self.db.get_kv(f"prompt:{name}") or load_prompt(name)

    def system_prompt(self, agent: str) -> str:
        """Prompt système = rôle commun + rôle de l'agent + guide éditorial + derniers retours."""
        parts = [self.agent_prompt("_commun"), self.agent_prompt(agent)]
        parts.append("## Guide éditorial (rédigé par Damien)\n\n" + self.db.editorial_guide())
        rf = report_feedback(self.db, agent)[:8]
        if rf:
            parts.append(
                "## Ce que Damien pense de tes derniers rapports\n\nAdapte ton travail en conséquence : ce qu'il "
                "juge inutile, arrête de le faire ; ce qu'il juge utile, garde-le.\n\n"
                + "\n".join(f"- {f['date']} [{'utile' if f['utile'] else 'pas utile'}] {f['commentaire']}" for f in rf))
        from ..edits import recent_for

        rt = recent_for(self.db, agent)
        if rt:
            parts.append(
                "## Ce que Damien a retouché dans tes dernières propositions\n\nIl a validé, mais après avoir "
                "corrigé ces champs : repère ce qui ne lui convenait pas (ton, précision, longueur, angle) et "
                "propose directement dans son sens la prochaine fois.\n\n"
                + "\n".join(f"- « {x['titre'][:80]} », {x['champ']} : « {x['ia'][:160]} » → « {x['damien'][:160]} »"
                             for x in rt))
        fb = self.db.recent_feedback(agent=agent, limit=12)
        if fb:
            lines = [
                f"- [{f['verdict']}] « {f['title']} » : {f['comment']}" for f in reversed(fb)
            ]
            parts.append(
                "## Derniers retours de Damien sur ton travail\n\n"
                "Tiens-en compte systématiquement : ils priment sur tes habitudes.\n\n"
                + "\n".join(lines)
            )
        return "\n\n".join(parts)

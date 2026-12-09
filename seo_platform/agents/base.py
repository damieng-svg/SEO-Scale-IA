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


@dataclass
class Context:
    settings: Settings
    db: Database
    llm: LLM
    site: SiteReader
    gsc: SearchConsole | None = None
    run_id: int | None = None
    today: date = field(default_factory=date.today)

    def log(self, message: str) -> None:
        if self.run_id is not None:
            self.db.log_run(self.run_id, message)

    def system_prompt(self, agent: str) -> str:
        """Prompt système = rôle commun + rôle de l'agent + guide éditorial + derniers retours."""
        parts = [load_prompt("_commun"), load_prompt(agent)]
        parts.append("## Guide éditorial (rédigé par Damien)\n\n" + self.db.editorial_guide())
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

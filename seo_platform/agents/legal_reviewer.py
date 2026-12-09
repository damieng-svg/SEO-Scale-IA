"""Legal Reviewer : contrôle déontologique de chaque contenu avant validation."""
from __future__ import annotations

import json

from .base import Context
from .schemas import ComplianceReport

AGENT = "legal_reviewer"


def review(ctx: Context, content_type: str, content: dict) -> dict:
    prompt = (
        f"Type de contenu : {content_type}\n"
        "Cadre : contenu publié sur le site de l'agence seo-avocat.fr (cadre A), qui donne des conseils "
        "aux avocats (cadre B pour tout conseil donné).\n\n"
        "Contenu à contrôler (JSON) :\n"
        f"{json.dumps(content, ensure_ascii=False, indent=2)}"
    )
    report = ctx.llm.structured(
        system=ctx.system_prompt(AGENT), prompt=prompt, schema=ComplianceReport, effort="high",
        max_tokens=16000,
    )
    return report.model_dump()

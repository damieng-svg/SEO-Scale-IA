"""SEO Analyst : collecte Search Console, calculs, enseignements."""
from __future__ import annotations

import json

from ..analysis import Analysis, analyze
from ..sources.gsc import period
from .base import Context
from .schemas import AnalystReport

AGENT = "seo_analyst"


def collect(ctx: Context) -> Analysis | None:
    if ctx.gsc is None:
        ctx.log("Search Console non configurée : analyse ignorée.")
        return None
    cur_start, cur_end = period(28, today=ctx.today)
    prev_start, prev_end = period(28, offset_days=28, today=ctx.today)
    current = ctx.gsc.query(cur_start, cur_end, ["query", "page"], row_limit=5000)
    previous = ctx.gsc.query(prev_start, prev_end, ["query", "page"], row_limit=5000)
    ctx.log(f"GSC : {len(current)} lignes ({cur_start} → {cur_end}), {len(previous)} lignes période précédente.")
    result = analyze(current, previous)
    ctx.db.save_metrics(
        cur_end.isoformat(),
        {
            "period": [cur_start.isoformat(), cur_end.isoformat()],
            "current": result.current.__dict__,
            "previous": result.previous.__dict__,
        },
    )
    return result


def report(ctx: Context, analysis: Analysis) -> AnalystReport:
    data = analysis.to_dict()
    data.pop("top_queries", None)
    prompt = (
        "Voici les constats calculés sur les 28 derniers jours (période précédente pour comparaison) :\n\n"
        f"{json.dumps(data, ensure_ascii=False, indent=2)}"
    )
    return ctx.llm.structured(
        system=ctx.system_prompt(AGENT), prompt=prompt, schema=AnalystReport, effort="medium",
        max_tokens=16000,
    )

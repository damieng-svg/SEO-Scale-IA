"""SEO Director : orchestre la journée de travail et rédige le rapport quotidien."""
from __future__ import annotations

import json
import traceback

from ..db import REVISION
from . import content_strategist, content_writer, seo_analyst, technical_seo
from .base import Context
from .schemas import DirectorBrief

AGENT = "seo_director"

REVISERS = {
    "meta_update": technical_seo.revise_meta,
    "content_brief": content_strategist.revise_brief,
    "article_draft": content_writer.revise_article,
}


class Budget:
    """Nombre maximal de nouvelles propositions par jour (pour ne pas te noyer)."""

    def __init__(self, total: int):
        self.left = total

    def take(self, wanted: int) -> int:
        return max(0, min(wanted, self.left))

    def spend(self, n: int) -> None:
        self.left -= n


def run_day(ctx: Context) -> dict:
    """Exécute la boucle quotidienne : observer, analyser, produire, contrôler, présenter."""
    done: list[str] = []
    errors: list[str] = []
    budget = Budget(ctx.settings.max_daily_proposals)

    def step(name: str, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # une étape en échec ne bloque pas les autres
            ctx.log(f"ERREUR {name} : {exc}\n{traceback.format_exc(limit=3)}")
            errors.append(f"{name} : {exc}")
            return None

    # 1. Corrections demandées par Damien (prioritaires)
    for old in reversed(ctx.db.list_proposals(status=REVISION)):
        if budget.left <= 0:
            break
        reviser = REVISERS.get(old["kind"])
        if reviser and step(f"correction #{old['id']}", reviser, ctx, old):
            budget.spend(1)
            done.append(f"Correction de « {old['title']} » selon ton retour")

    # 2. Observer / analyser
    analysis = step("SEO Analyst (collecte)", seo_analyst.collect, ctx)
    analyst_report = step("SEO Analyst (analyse)", seo_analyst.report, ctx, analysis) if analysis else None
    if analyst_report:
        done.append("Analyse Search Console des 28 derniers jours")

    # 3. Rédaction des briefs validés
    ids = step("Content Writer", content_writer.write_from_approved_briefs, ctx, budget.take(2)) or []
    budget.spend(len(ids))
    if ids:
        done.append(f"{len(ids)} article(s) rédigé(s) à partir de tes briefs validés")

    # 4. Optimisations on-page
    if analysis:
        ids = step("Technical SEO (metas)", technical_seo.propose_meta_updates, ctx, analysis, budget.take(2)) or []
        budget.spend(len(ids))
        if ids:
            done.append(f"{len(ids)} proposition(s) de title/meta")

    # 5. Stratégie éditoriale : chaque semaine, ou si la file de contenus est vide
    open_briefs = ctx.db.list_proposals(status=["pending", "approved"], kind="content_brief")
    if ctx.today.weekday() == ctx.settings.strategist_weekday or not open_briefs:
        ids = step("Content Strategist", content_strategist.propose_plan, ctx, analysis, budget.take(3)) or []
        budget.spend(len(ids))
        if ids:
            done.append(f"{len(ids)} brief(s) de contenu proposé(s)")

    # 6. Audit technique hebdomadaire
    tech = None
    if ctx.today.weekday() == ctx.settings.strategist_weekday:
        tech = step("Technical SEO (audit)", technical_seo.audit_pages, ctx)
        if tech:
            for issue in tech.problemes:
                if issue.gravite == "mineur":
                    continue
                key = f"tech:{issue.url}:{issue.probleme[:50]}"
                if ctx.db.has_open_dedup(key):
                    continue
                ctx.db.add_proposal(
                    agent="technical_seo", kind="tech_fix", run_id=ctx.run_id, dedup_key=key,
                    title=f"[{issue.gravite}] {issue.probleme}", summary=issue.url,
                    payload=issue.model_dump(),
                )
            done.append("Audit technique hebdomadaire des pages")

    # 7. Rapport du SEO Director
    queue = ctx.db.list_proposals(status="pending", limit=30)
    material = {
        "travail_effectue": done,
        "erreurs_techniques": errors,
        "kpis_28j": analysis.to_dict()["current"] if analysis else None,
        "kpis_28j_precedents": analysis.to_dict()["previous"] if analysis else None,
        "rapport_analyst": analyst_report.model_dump() if analyst_report else None,
        "audit_technique": tech.model_dump() if tech else None,
        "file_de_validation": [
            {"id": p["id"], "agent": p["agent"], "titre": p["title"], "resume": p["summary"],
             "deontologie": (p["compliance"] or {}).get("verdict")}
            for p in queue
        ],
    }
    brief = step(
        "SEO Director",
        lambda: ctx.llm.structured(
            system=ctx.system_prompt(AGENT),
            prompt="Prépare le rapport du jour à partir de ces éléments :\n"
            + json.dumps(material, ensure_ascii=False, indent=1),
            schema=DirectorBrief, effort="medium", max_tokens=16000,
        ),
    )
    return {
        "director": brief.model_dump() if brief else None,
        "analyst": analyst_report.model_dump() if analyst_report else None,
        "done": done,
        "errors": errors,
    }

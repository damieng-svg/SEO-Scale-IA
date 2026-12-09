"""SEO Director : enquête, décide, délègue, contrôle et rend compte."""
from __future__ import annotations

import json
import traceback
from datetime import date, timedelta

from pydantic import BaseModel, Field

from .. import impact
from ..db import REVISION, now_iso
from ..profile import get_profile, objectives, profile_block
from ..sources.gsc import period
from . import content_strategist, content_writer, seo_analyst, technical_seo
from .base import Context

AGENT = "seo_director"
MAX_MISSIONS = 3
FILTERED = "filtered"  # écarté par le Director avant d'arriver à Damien


# ---- Rapport final ---------------------------------------------------------
class Review(BaseModel):
    proposal_id: int
    garder: bool = Field(description="false = écarté, Damien ne le verra pas dans sa file")
    note: str = Field(description="Ton avis en une phrase : pourquoi c'est utile, ou pourquoi tu l'écartes")
    minutes: int = Field(description="Temps estimé pour que Damien le valide")


class ActionPrioritaire(BaseModel):
    action: str
    pourquoi: str = Field(description="Justification business en une phrase")
    score: float = Field(description="Score de priorité sur 25 (repris de la mission quand elle existe)")


class DirectorDaily(BaseModel):
    """Rapport quotidien au format de Damien : 7 rubriques, lisible en 15 minutes."""
    titre_du_jour: str
    situation_generale: str = Field(description="1. Situation générale en 2 à 4 phrases, chiffres à l'appui")
    point_objectifs: str = Field(description="Où en est-on par rapport à l'objectif d'analyses offertes ; dis si la donnée manque")
    actions_realisees: list[str] = Field(description="2. Uniquement ce qui a réellement été exécuté aujourd'hui")
    problemes: list[str] = Field(description="3. Problèmes détectés, en distinguant fait et hypothèse")
    opportunites: list[str] = Field(description="4. Opportunités identifiées, business d'abord")
    actions_prioritaires: list[ActionPrioritaire] = Field(description="5. Cinq au maximum, triées par score décroissant")
    validations: list[str] = Field(description="6. Ce que Damien doit valider aujourd'hui, avec le temps estimé")
    objectifs_demain: list[str] = Field(description="7. Ce que l'équipe fera au prochain passage")
    revue: list[Review]


# ---- Outils du Director ------------------------------------------------------
def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name, "description": description, "strict": True,
        "input_schema": {"type": "object", "properties": properties, "required": required,
                         "additionalProperties": False},
    }


TOOLS = [
    _tool(
        "search_console",
        "Interroge la Search Console de seo-avocat.fr. Utilise des filtres pour creuser une requête ou une page.",
        {
            "dimensions": {"type": "array", "items": {"type": "string", "enum": ["query", "page", "date", "device"]}},
            "jours": {"type": "integer", "description": "Période en jours (7 à 90)"},
            "filtre_requete": {"type": "string", "description": "Texte contenu dans la requête, vide sinon"},
            "filtre_page": {"type": "string", "description": "Texte contenu dans l'URL, vide sinon"},
            "limite": {"type": "integer", "description": "Nombre de lignes (max 200)"},
        },
        ["dimensions", "jours", "filtre_requete", "filtre_page", "limite"],
    ),
    _tool(
        "lire_page",
        "Lit une page web (la nôtre ou celle d'un concurrent) : title, meta, H1, intertitres, début du texte.",
        {"url": {"type": "string"}},
        ["url"],
    ),
    _tool(
        "historique",
        "Décisions de Damien (validé, refusé, commentaires) et impact mesuré des actions passées à 14 et 28 jours.",
        {},
        [],
    ),
    _tool(
        "confier_mission",
        "Confie une mission à un agent spécialisé (3 par jour au maximum). Toute mission doit être justifiée.",
        {
            "agent": {"type": "string", "enum": ["technical_seo", "content_strategist"]},
            "type": {"type": "string", "enum": ["meta", "brief", "audit"]},
            "cible": {"type": "string", "description": "URL pour meta, requête pour brief, vide pour audit"},
            "requete": {"type": "string", "description": "Requête principale visée"},
            "consigne": {"type": "string", "description": "Angle, contraintes, ce qu'il faut absolument faire"},
            "intention_commerciale": {"type": "string", "enum": ["forte", "moyenne", "faible"]},
            "justification_business": {"type": "string"},
            "impact_attendu": {"type": "string"},
            "critere_succes": {"type": "string", "description": "Mesurable à 28 jours"},
            "impact_commercial": {"type": "integer", "description": "1 à 5 : rapproche-t-elle d'une analyse offerte ?"},
            "impact_seo": {"type": "integer", "description": "1 à 5"},
            "urgence": {"type": "integer", "description": "1 à 5"},
            "facilite": {"type": "integer", "description": "1 à 5 (5 = très facile)"},
            "confiance": {"type": "integer", "description": "1 à 5 : solidité des données qui fondent la mission"},
            "risques": {"type": "string"},
            "cout_estime": {"type": "string", "description": "Temps agent / API et minutes de Damien"},
            "recommandation": {"type": "string"},
        },
        ["agent", "type", "cible", "requete", "consigne", "intention_commerciale", "justification_business",
         "impact_attendu", "critere_succes", "impact_commercial", "impact_seo", "urgence", "facilite",
         "confiance", "risques", "cout_estime", "recommandation"],
    ),
    _tool(
        "terminer_journee",
        "Termine ton enquête : diagnostic du jour et, si besoin, proposition de nouveau plan trimestriel.",
        {
            "diagnostic": {"type": "string"},
            "signaux": {"type": "array", "items": {"type": "string"}},
            "nouveau_plan": {"type": "string", "description": "Plan trimestriel complet en Markdown, vide si inchangé"},
            "justification_plan": {"type": "string"},
        },
        ["diagnostic", "signaux", "nouveau_plan", "justification_plan"],
    ),
]


SCORE_FIELDS = ("impact_commercial", "impact_seo", "urgence", "facilite", "confiance")


def priority_score(m: dict) -> float:
    """(commercial × 2 + SEO + urgence + facilité) × confiance / 5, sur 25. Chaque note est ramenée entre 1 et 5."""
    n = {k: max(1, min(int(m.get(k) or 1), 5)) for k in SCORE_FIELDS}
    return round((n["impact_commercial"] * 2 + n["impact_seo"] + n["urgence"] + n["facilite"]) * n["confiance"] / 5, 1)


def _handlers(ctx: Context, missions: list[dict]) -> dict:
    def search_console(args: dict):
        if ctx.gsc is None:
            return {"erreur": "Search Console non connectée"}
        days = max(7, min(int(args.get("jours") or 28), 90))
        start, end = period(days, today=ctx.today)
        filters = {"query": args.get("filtre_requete", ""), "page": args.get("filtre_page", "")}
        rows = ctx.gsc.query(start, end, args.get("dimensions") or ["query"],
                             row_limit=max(1, min(int(args.get("limite") or 50), 200)),
                             filters={k: v for k, v in filters.items() if v})
        return {"periode": [start.isoformat(), end.isoformat()],
                "lignes": [{"cles": r.keys, "clics": r.clicks, "impressions": r.impressions,
                            "ctr": round(r.ctr, 4), "position": round(r.position, 1)} for r in rows]}

    def lire_page(args: dict):
        info = ctx.site.page(args["url"])
        if info is None:
            return {"erreur": "page inaccessible"}
        return {"url": info.url, "title": info.title, "meta": info.meta_description, "h1": info.h1,
                "mots": info.word_count, "intertitres": info.headings, "texte": info.text[:4000]}

    def historique(_args: dict):
        decided = [p for p in ctx.db.list_proposals(limit=60) if p["status"] != "pending"]
        return {
            "decisions": [{"titre": p["title"], "agent": p["agent"], "statut": p["status"],
                           "retour_damien": p.get("feedback"), "date": p["created_at"][:10]} for p in decided[:40]],
            "impacts": impact.summary(ctx.db),
        }

    def confier_mission(args: dict):
        if len(missions) >= MAX_MISSIONS:
            return {"refus": f"Maximum {MAX_MISSIONS} missions par jour atteint. Garde les plus importantes."}
        if args["type"] == "audit":
            last = ctx.db.get_kv("last_audit")
            if last and date.fromisoformat(last) > ctx.today - timedelta(days=6):
                return {"refus": f"Audit déjà fait le {last} : un par semaine au plus."}
        elif not args.get("cible") or not args.get("critere_succes"):
            return {"refus": "Mission incomplète : cible et critère de succès obligatoires."}
        mission = dict(args) | {"score_priorite": priority_score(args)}
        missions.append(mission)
        return {"ok": f"Mission {len(missions)} enregistrée pour {args['agent']}, "
                      f"score de priorité {mission['score_priorite']}/25."}

    return {"search_console": search_console, "lire_page": lire_page, "historique": historique,
            "confier_mission": confier_mission}


def investigate(ctx: Context, analysis, analyst_report) -> tuple[dict, list[dict]]:
    """Phase d'enquête du Director (boucle avec outils). Renvoie le diagnostic et les missions décidées."""
    profile = get_profile(ctx.db)
    plan = ctx.db.get_kv("seo_plan")
    pending = ctx.db.list_proposals(status=["pending", "approved"], limit=30)
    prompt = "\n\n".join([
        f"Nous sommes le {ctx.today.isoformat()} (jour {ctx.today.isoweekday()} de la semaine, 1 = lundi).",
        profile_block(profile),
        "## Plan SEO trimestriel validé\n" + (plan or "Aucun plan validé pour l'instant : propose-en un "
                                             "(objectifs du trimestre, clusters prioritaires, feuille de route, "
                                             "indicateurs) dans `terminer_journee`."),
        "## Constats calculés (28 j vs 28 j précédents)\n"
        + (json.dumps({k: v for k, v in analysis.to_dict().items() if k != "top_queries"}, ensure_ascii=False)
           if analysis else "Search Console non disponible aujourd'hui."),
        "## Lecture du SEO Analyst\n" + (analyst_report.model_dump_json() if analyst_report else "—"),
        "## Déjà dans la file (en attente ou validé, ne pas redemander)\n"
        + ("\n".join(f"- [{p['kind']}] {p['title']}" for p in pending) or "Rien."),
        "Enquête avec tes outils, décide tes missions du jour avec `confier_mission`, puis appelle `terminer_journee`.",
    ])
    missions: list[dict] = []
    result = ctx.llm.run_agent(
        system=ctx.system_prompt(AGENT), prompt=prompt, tools=TOOLS, handlers=_handlers(ctx, missions),
        finish_tool="terminer_journee", effort="high", web_search=bool(profile.get("visibilite_ia", True)),
    )
    return result, missions


def execute_missions(ctx: Context, missions: list[dict], analysis) -> list[int]:
    created: list[int] = []
    for m in sorted(missions, key=lambda x: -x.get("score_priorite", 0)):
        pid = None
        if m["type"] == "meta":
            pid = technical_seo.mission_meta(ctx, m)
        elif m["type"] == "brief":
            pid = content_strategist.mission_brief(ctx, m, analysis)
        elif m["type"] == "audit":
            audit = technical_seo.audit_pages(ctx)
            ctx.db.set_kv("last_audit", ctx.today.isoformat())
            for issue in (audit.problemes if audit else []):
                if issue.gravite == "mineur":
                    continue
                key = f"tech:{issue.url}:{issue.probleme[:50]}"
                if not ctx.db.has_open_dedup(key):
                    created.append(ctx.db.add_proposal(
                        agent="technical_seo", kind="tech_fix", run_id=ctx.run_id, dedup_key=key,
                        title=f"[{issue.gravite}] {issue.probleme}", summary=issue.url,
                        payload=issue.model_dump() | {"mission": m}))
        if pid:
            created.append(pid)
    return created


def run_day(ctx: Context) -> dict:
    """Boucle quotidienne : observer, diagnostiquer, décider, déléguer, contrôler, rendre compte."""
    done: list[str] = []
    errors: list[str] = []

    def step(name: str, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # une étape en échec ne bloque pas les autres
            ctx.log(f"ERREUR {name} : {exc}\n{traceback.format_exc(limit=3)}")
            errors.append(f"{name} : {exc}")
            return None

    # 1. Corrections demandées par Damien
    revisers = {"meta_update": technical_seo.revise_meta, "content_brief": content_strategist.revise_brief,
                "article_draft": content_writer.revise_article}
    for old in reversed(ctx.db.list_proposals(status=REVISION)):
        reviser = revisers.get(old["kind"])
        if reviser and step(f"correction #{old['id']}", reviser, ctx, old):
            done.append(f"Correction de « {old['title']} » selon ton retour")

    # 2. Mesure d'impact des actions passées
    measured = step("Mesure d'impact", impact.track, ctx.db, ctx.gsc, ctx.settings.site_url, ctx.today) or []
    if measured:
        done.append(f"{len(measured)} mesure(s) d'impact à 14/28 jours")

    # 3. Observer
    analysis = step("SEO Analyst (collecte)", seo_analyst.collect, ctx)
    analyst_report = step("SEO Analyst (analyse)", seo_analyst.report, ctx, analysis) if analysis else None

    # 4. Rédaction des briefs validés par Damien
    ids = step("Content Writer", content_writer.write_from_approved_briefs, ctx, 2) or []
    if ids:
        done.append(f"{len(ids)} article(s) rédigé(s) à partir de tes briefs validés")

    # 5. Le Director enquête et décide
    investigation = step("SEO Director (enquête)", investigate, ctx, analysis, analyst_report)
    diagnostic, missions = investigation if investigation else ({}, [])
    if (diagnostic.get("nouveau_plan") or "").strip() and not ctx.db.has_open_dedup("plan"):
        ctx.db.add_proposal(
            agent=AGENT, kind="strategy_update", run_id=ctx.run_id, dedup_key="plan",
            title="Plan SEO trimestriel : proposition", summary=diagnostic.get("justification_plan", ""),
            payload={"plan": diagnostic["nouveau_plan"], "ancien_plan": ctx.db.get_kv("seo_plan"),
                     "justification": diagnostic.get("justification_plan", "")},
        )
        done.append("Proposition de plan SEO trimestriel")

    # 6. Les agents exécutent les missions
    created = step("Missions", execute_missions, ctx, missions, analysis) or []
    if missions:
        done.append(f"{len(missions)} mission(s) confiée(s), {len(created)} livrable(s) produit(s)")

    # 7. Contrôle qualité + rapport
    queue = ctx.db.list_proposals(status="pending", limit=40)
    new_ids = {p["id"] for p in queue if p["run_id"] == ctx.run_id}
    material = {
        "date": ctx.today.isoformat(),
        "objectifs": objectives(get_profile(ctx.db)),
        "travail_effectue": done,
        "erreurs_techniques": errors,
        "diagnostic_du_director": diagnostic,
        "missions_confiees": missions,
        "kpis_28j": analysis.to_dict()["current"] if analysis else None,
        "kpis_28j_precedents": analysis.to_dict()["previous"] if analysis else None,
        "livrables_a_controler": [
            {"proposal_id": p["id"], "agent": p["agent"], "type": p["kind"], "titre": p["title"],
             "contenu": {k: v for k, v in p["payload"].items() if k not in ("corps_html", "ancien_plan")},
             "deontologie": p["compliance"]}
            for p in queue if p["id"] in new_ids
        ],
        "deja_en_attente_de_damien": [{"id": p["id"], "titre": p["title"]} for p in queue if p["id"] not in new_ids],
    }
    report = step(
        "SEO Director (rapport)",
        lambda: ctx.llm.structured(
            system=ctx.system_prompt(AGENT),
            prompt="Contrôle les livrables du jour (garder ou écarter, avec une note) puis rédige ton rapport à "
                   "Damien en 7 rubriques, lisible en moins de 5 minutes : phrases courtes, pas de jargon inutile. "
                   "N'annonce comme réalisé que ce qui figure dans `travail_effectue` ou `missions_confiees`. "
                   "Reprends le `score_priorite` des missions dans tes actions prioritaires.\n\n" + json.dumps(material, ensure_ascii=False, indent=1),
            schema=DirectorDaily, effort="high", max_tokens=16000,
        ),
    )
    if report:
        for r in report.revue:
            if r.proposal_id not in new_ids:
                continue
            p = ctx.db.get_proposal(r.proposal_id)
            ctx.db.update_payload(r.proposal_id, p["payload"] | {"note_director": r.note, "minutes": r.minutes})
            if not r.garder:
                ctx.db.set_status(r.proposal_id, FILTERED, apply_result=f"Écarté par le SEO Director : {r.note}",
                                  decided_at=now_iso())
    return {
        "director": report.model_dump() if report else None,
        "diagnostic": diagnostic,
        "missions": missions,
        "analyst": analyst_report.model_dump() if analyst_report else None,
        "done": done,
        "errors": errors,
    }

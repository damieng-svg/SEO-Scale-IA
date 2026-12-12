"""SEO Director : enquête, décide, délègue, contrôle et rend compte."""
from __future__ import annotations

import json
import traceback
from datetime import date, timedelta

from pydantic import BaseModel, Field

from . import tech_api
from .. import ai_visibility, content_inventory, extras, google_rules, google_watch, impact, leads, tech_crawl
from ..db import REVISION, now_iso
from ..analysis import normalize
from ..profile import get_profile, objectives, profile_block
from . import authority, competitor_watch, conversion, content_strategist, content_writer, seo_analyst, technical_seo
from .base import Context
from .tools import LIRE_PAGE, SEARCH_CONSOLE, lire_page_handler, search_console_handler, tool

AGENT = "seo_director"
MAX_MISSIONS = 6  # par semaine (Damien veut accélérer, 2026-12-12)
DAILY_MAX = 2
DAILY_MIN_URGENCE = 3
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
    apprentissages: list[str] = Field(description="Prévu contre réel : ce que les actions mesurées à J+28 t'apprennent "
                                                  "(critère atteint ou non, et comment tu ajustes tes notes). Vide si rien n'est mesuré.")
    revue: list[Review]


# ---- Outils du Director ------------------------------------------------------
_tool = tool

TOOLS = [
    SEARCH_CONSOLE,
    LIRE_PAGE,
    _tool(
        "historique",
        "Décisions de Damien (validé, refusé, commentaires) et impact mesuré des actions passées à 14 et 28 jours.",
        {},
        [],
    ),
    _tool(
        "confier_mission",
        "Confie une mission à un agent (technical_seo : meta, audit, schema ou maillage ; content_strategist : brief) ou une action "
        "concrète à Damien (agent damien, type action) pour ce qu'aucun agent ne sait faire : apparaître sur un site "
        "cité par les IA, améliorer la conversion d'une page, corriger une annonce, maillage, données structurées… "
        "Le nombre de missions autorisé dépend du mode du jour. Zéro mission est une bonne réponse si rien ne le justifie.",
        {
            "agent": {"type": "string", "enum": ["technical_seo", "content_strategist", "damien"]},
            "type": {"type": "string", "enum": ["meta", "brief", "audit", "schema", "maillage", "action"]},
            "titre": {"type": "string", "description": "Titre court et concret (verbe d'action)"},
            "cible": {"type": "string", "description": "URL pour meta, schema, maillage (page qui doit recevoir les liens) ou action sur une page, requête pour brief, vide sinon"},
            "requete": {"type": "string", "description": "Requête principale visée"},
            "consigne": {"type": "string", "description": "Angle, contraintes ; pour une action Damien : les étapes précises, faisables sans toi"},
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
            "minutes_damien": {"type": "integer", "description": "Minutes de travail demandées à Damien (0 si aucune)"},
            "recommandation": {"type": "string"},
        },
        ["agent", "type", "titre", "cible", "requete", "consigne", "intention_commerciale", "justification_business",
         "impact_attendu", "critere_succes", "impact_commercial", "impact_seo", "urgence", "facilite",
         "confiance", "risques", "cout_estime", "minutes_damien", "recommandation"],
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


def _handlers(ctx: Context, missions: list[dict], weekly: bool = True) -> dict:
    def historique(_args: dict):
        decided = [p for p in ctx.db.list_proposals(limit=60) if p["status"] != "pending"]
        return {
            "decisions": [{"titre": p["title"], "agent": p["agent"], "statut": p["status"],
                           "retour_damien": p.get("feedback"), "date": p["created_at"][:10]} for p in decided[:40]],
            "impacts": impact.summary(ctx.db),
        }

    def confier_mission(args: dict):
        limit = MAX_MISSIONS if weekly else DAILY_MAX
        if len(missions) >= limit:
            return {"refus": f"Maximum {limit} mission(s) dans ce mode. Garde la plus importante."}
        if not weekly and int(args.get("urgence") or 0) < DAILY_MIN_URGENCE:
            return {"refus": f"Contrôle quotidien : seules les missions pressantes (urgence ≥ {DAILY_MIN_URGENCE}) sont acceptées. "
                             "Garde l'idée pour le plan d'action de la semaine."}
        valid = {"technical_seo": ("meta", "audit", "schema", "maillage"), "content_strategist": ("brief",), "damien": ("action",)}
        if args["type"] not in valid.get(args["agent"], ()):
            return {"refus": f"Le type {args['type']} ne correspond pas à l'agent {args['agent']}."}
        if args["type"] == "action" and int(args.get("minutes_damien") or 0) > 60:
            return {"refus": "Action trop lourde pour Damien (plus de 60 min) : découpe-la."}
        if args["type"] == "audit":
            last = ctx.db.get_kv("last_audit")
            if last and date.fromisoformat(last) > ctx.today - timedelta(days=6):
                return {"refus": f"Audit déjà fait le {last} : un par semaine au plus."}
        elif (args["type"] != "action" and not args.get("cible")) or not args.get("critere_succes"):
            return {"refus": "Mission incomplète : cible et critère de succès obligatoires."}
        mission = dict(args) | {"score_priorite": priority_score(args)}
        missions.append(mission)
        return {"ok": f"Mission {len(missions)} enregistrée pour {args['agent']}, "
                      f"score de priorité {mission['score_priorite']}/25."}

    return {"search_console": search_console_handler(ctx), "lire_page": lire_page_handler(ctx), "historique": historique,
            "confier_mission": confier_mission}


HISTORY_KEY = "director_history"
PLANNING_KEY = "last_director_planning"


def is_planning_day(ctx: Context) -> bool:
    """Plan d'action hebdomadaire le jour choisi (lundi par défaut), ou si le dernier date de plus de 6 jours."""
    last = ctx.db.get_kv(PLANNING_KEY)
    if not last:
        return True
    last_d = date.fromisoformat(last)
    return last_d < ctx.today and (ctx.today.weekday() == ctx.settings.strategist_weekday
                                   or last_d <= ctx.today - timedelta(days=7))


def history(ctx: Context) -> list[dict]:
    raw = ctx.db.get_kv(HISTORY_KEY)
    return json.loads(raw) if raw else []


def _remember(ctx: Context, report: "DirectorDaily | None", diagnostic: dict, missions: list[dict], weekly: bool):
    item = {"date": ctx.today.isoformat(), "mode": "plan hebdo" if weekly else "contrôle quotidien",
            "diagnostic": (diagnostic.get("diagnostic") or "")[:600],
            "missions": [{"titre": m.get("titre"), "score": m.get("score_priorite"), "impact_attendu": m.get("impact_attendu")}
                         for m in missions]}
    if report:
        item |= {"titre": report.titre_du_jour,
                 "priorites": [f"{a.action} ({a.score}/25)" for a in report.actions_prioritaires],
                 "apprentissages": report.apprentissages}
    ctx.db.set_kv(HISTORY_KEY, json.dumps(([item] + history(ctx))[:14], ensure_ascii=False))


def calibration(ctx: Context) -> list[dict]:
    """Prévu contre réel : missions mesurées à J+28."""
    out = []
    for i in impact.summary(ctx.db, limit=30):
        if isinstance(i.get("j28_sur_14j"), dict):
            out.append(i)
    return out[:10]


def investigate(ctx: Context, analysis, analyst_report, weekly: bool = True) -> tuple[dict, list[dict]]:
    """Phase d'enquête du Director (boucle avec outils). Renvoie le diagnostic et les missions décidées."""
    profile = get_profile(ctx.db)
    plan = ctx.db.get_kv("seo_plan")
    pending = ctx.db.list_proposals(status=["pending", "approved"], limit=30)
    prompt = "\n\n".join([
        f"Nous sommes le {ctx.today.isoformat()} (jour {ctx.today.isoweekday()} de la semaine, 1 = lundi).",
        ("## Mode : PLAN D'ACTION HEBDOMADAIRE\nEnquête à fond, décide jusqu'à 6 missions pour la semaine "
         "(agents ou actions pour Damien), dont au moins une d'autorité ou de présence dans les IA, et propose un "
         "nouveau plan trimestriel seulement si le contexte a changé. Damien veut accélérer : ne repousse pas à "
         "plus tard ce qui peut être lancé cette semaine.")
        if weekly else
        ("## Mode : CONTRÔLE QUOTIDIEN\nVérifie rapidement que rien d'urgent ne s'est produit (chute forte, page "
         "désindexée, rendez-vous à exploiter, erreur dans une IA). Deux missions au plus, seulement si elles "
         "ne peuvent pas attendre lundi (urgence ≥ 3) : un signal à saisir (requête qui monte, question IA où un "
         "concurrent est cité, rendez-vous à exploiter) compte autant qu'un problème. Sinon « rien à signaler, on "
         "suit le plan de la semaine ». Pas de recherche web."),
        profile_block(profile),
        "## Tes derniers rapports (reste cohérent ; si tu changes d'avis, dis pourquoi)\n"
        + (json.dumps(history(ctx)[:3 if weekly else 2], ensure_ascii=False) if history(ctx) else "Aucun : premier jour."),
        "## Prévu contre réel (missions mesurées à J+28)\n"
        + (json.dumps(calibration(ctx), ensure_ascii=False) if calibration(ctx) else
           "Aucune mission encore mesurée à J+28."),
        "## Tes actions confiées à Damien (validées, pas encore faites)\n"
        + ("\n".join(f"- {p['title']} (depuis le {p['created_at'][:10]})"
                     for p in ctx.db.list_proposals(status="approved", kind="owner_action", limit=20)) or "Aucune."),
        "## Registre des rendez-vous (analyses offertes, source demandée par Damien)\n"
        + json.dumps(leads.summary(ctx.db, ctx.today, objectives(profile)["analyses_offertes_necessaires_par_mois"]),
                     ensure_ascii=False),
        "## Visibilité dans les IA (dernier relevé hebdomadaire et précédent)\n"
        + json.dumps(_ai_brief(ctx), ensure_ascii=False),
        "## Santé technique du site (contrôle quotidien du Technical SEO, sans IA)\n"
        + json.dumps(tech_crawl.summary(technical_seo.latest(ctx.db)), ensure_ascii=False),
        "## Contenus : inventaire (statut de chaque page), bilan des articles, pages par matière, questions IA sans nous\n"
        + json.dumps(content_inventory.brief_for_agents(ctx.db), ensure_ascii=False),
        "## Mises à jour de Google (core updates et annonces récentes de la veille hebdomadaire)\n"
        + json.dumps(google_watch.for_agents(ctx.db), ensure_ascii=False),
        "## Veille concurrents (positions réelles sur nos requêtes clés, leurs nouveautés, IA, trous à combler ; "
        "une alerte éventuelle est à arbitrer)\n"
        + json.dumps(competitor_watch.for_agents(ctx.db), ensure_ascii=False),
        "## Autorité (liens entrants, recherches de marque, opportunités envoyées ou obtenues, profils de marque)\n"
        + json.dumps(authority.for_agents(ctx.db), ensure_ascii=False),
        "## Conversion (entonnoir visites -> clic Réserver -> rendez-vous -> signé, fuite principale, tests en "
        "cours et ce qu'ils ont appris, objections des appels)\n"
        + json.dumps(conversion.for_agents(ctx.db), ensure_ascii=False),
        "## Corrections techniques et balisages validés, pas encore faits par Damien\n"
        + ("\n".join(f"- {p['title']} (depuis le {p['created_at'][:10]})"
                     for k in ("tech_fix", "schema_markup", "internal_links")
                     for p in ctx.db.list_proposals(status="approved", kind=k, limit=20)) or "Aucun."),
        "## GA4, Bing Webmaster, indexation Google (si connectés)\n"
        + (json.dumps(extras.latest(ctx.db), ensure_ascii=False) if extras.latest(ctx.db) else "Non connectés."),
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
        system=ctx.system_prompt(AGENT), prompt=prompt, tools=TOOLS, handlers=_handlers(ctx, missions, weekly),
        finish_tool="terminer_journee", effort="high" if weekly else "low", max_turns=15 if weekly else 8,
        web_search=weekly and bool(profile.get("visibilite_ia", True)),
    )
    return result, missions


def _ai_brief(ctx: Context) -> dict:
    s = ai_visibility.summary(ctx.db)
    if not s.get("disponible"):
        return {"disponible": False, "ia_connectees": [e.name for e in ctx.ai_engines]}
    for k in ("dernier", "precedent"):
        if s.get(k):
            s[k] = {x: y for x, y in s[k].items() if x != "extraits_ou_nous_sommes_cites"}
    return s


def execute_missions(ctx: Context, missions: list[dict], analysis) -> list[int]:
    created: list[int] = []
    for m in sorted(missions, key=lambda x: -x.get("score_priorite", 0)):
        pid = None
        if m["type"] == "meta":
            pid = technical_seo.mission_meta(ctx, m)
        elif m["type"] == "brief":
            pid = content_strategist.mission_brief(ctx, m, analysis)
        elif m["type"] == "action":
            key = "action:" + normalize(m.get("titre") or m.get("consigne", ""))[:80]
            if not ctx.db.has_open_dedup(key):
                pid = ctx.db.add_proposal(
                    agent=AGENT, kind="owner_action", run_id=ctx.run_id, dedup_key=key,
                    title=m.get("titre") or "Action à mener", summary=m.get("justification_business", ""),
                    payload={"url": m.get("cible", "") if str(m.get("cible", "")).startswith("http") else "",
                             "etapes": m.get("consigne", ""), "minutes_action": m.get("minutes_damien"), "mission": m})
        elif m["type"] == "audit":
            ctx.db.set_kv("last_audit", ctx.today.isoformat())
            created += technical_seo.mission_audit(ctx, m)
        elif m["type"] == "schema":
            pid = technical_seo.propose_schema(ctx, m["cible"], m)
        elif m["type"] == "maillage":
            pid = technical_seo.mission_maillage(ctx, m)
        if pid:
            created.append(pid)
    return created


class PlanRevision(BaseModel):
    plan: str = Field(description="Plan trimestriel complet en Markdown, réécrit selon le retour de Damien et les "
                                  "exigences du plan (semaine par semaine, contenu + autorité + IA en parallèle)")
    changements: list[str] = Field(description="Ce qui change par rapport au plan précédent, une ligne par point")
    justification: str


class PlanChallenge(BaseModel):
    verdict: str = Field(description="« ok » si le plan respecte toutes les exigences de Damien, sinon « a_refaire »")
    critiques: list[str] = Field(description="Chaque point où le plan est trop lent, trop prudent, séquentiel ou "
                                             "vague, avec la correction attendue")
    plan_corrige: str = Field(description="Si a_refaire : le plan complet corrigé en Markdown ; sinon vide")


DELAY_WORDS = ("si la collecte", "seulement si", "en attendant", "attendre", "plus tard", "à clarifier",
               "selon l'évolution", "à confirmer")


def plan_problems(plan: str, profile: dict) -> list[str]:
    """Contrôle sans IA des exigences de Damien sur le plan trimestriel (12/12/2026)."""
    import re

    t = plan or ""
    low = t.lower()
    pb = []
    weeks = {int(w) for w in re.findall(r"\bS(\d{1,2})\b", t) if 1 <= int(w) <= 14}
    if len(weeks) < 8:
        pb.append(f"Feuille de route pas semaine par semaine ({len(weeks)} semaine(s) nommées, S1 à S13 attendues).")
    m = re.search(r"\bS1\b(.*?)(\bS2\b|$)", t, re.S)
    s1 = (m.group(1) if m else "").lower()
    for word, label in (("article", "contenu"), ("autorit", "autorité"), ("ia", "IA")):
        if not re.search(r"\b" + word, s1):
            pb.append(f"Semaine 1 sans action {label} : les trois moteurs doivent démarrer en parallèle dès S1.")
    target = int(profile.get("articles_par_semaine") or 0)
    if target:
        counts = [int(n) for n in re.findall(r"(\d+)\s+(?:nouveaux\s+)?articles", low)]
        if not (re.search(rf"\b{target}\s+(?:nouveaux\s+)?articles?\s+(?:par|/)\s*semaine", low)
                or any(n >= target * 10 for n in counts)):
            pb.append(f"Le rythme de {target} nouveaux articles par semaine n'apparaît pas dans le plan.")
    if low.count("autorit") < 3:
        pb.append("Autorité trop peu présente : des actions nommées chaque semaine et un objectif chiffré.")
    if len(re.findall(r"\bia\b", low)) < 3:
        pb.append("Présence IA trop peu présente : des actions chaque semaine et une part de voix visée par moteur.")
    if len(set(re.findall(r"fin (décembre|janvier|février|mars)|\b(?:31/12|31/01|28/02|31/03)\b", low))) < 2:
        pb.append("Pas d'objectifs chiffrés à la fin de chaque mois.")
    delays = [w for w in DELAY_WORDS if w in low]
    if delays:
        pb.append("Conditions qui repoussent l'action : « " + " », « ".join(delays) + " ». Agir maintenant de façon "
                  "réversible, corriger ensuite.")
    return pb


def challenge_plan(ctx: Context, plan: str, feedback: str = "") -> tuple[str, dict]:
    """Contradicteur : confronte le plan aux exigences de Damien et le fait refaire une fois si besoin."""
    profile = get_profile(ctx.db)
    before = plan_problems(plan, profile)
    out = ctx.llm.structured(
        system=ctx.system_prompt(AGENT),
        prompt=("Tu es le contradicteur du SEO Director. Damien trouve ses plans trop lents et trop prudents. "
                "Challenge ce plan trimestriel contre les « Exigences du plan trimestriel » de tes consignes et le "
                "rythme du profil. Sois exigeant : tout ce qui est séquentiel, repoussé, conditionnel sans raison, "
                "vague (pas de sites, sujets ou chiffres nommés) ou sans objectif mensuel est à refaire. Si c'est à "
                "refaire, rends le plan complet corrigé.\n\n" + profile_block(profile)
                + (f"\n\n## Retour de Damien\n{feedback}" if feedback else "")
                + "\n\n## Problèmes trouvés par le contrôle automatique\n" + ("\n".join(f"- {p}" for p in before)
                                                                              or "Aucun.")
                + "\n\n## Plan à challenger\n" + plan),
        schema=PlanChallenge, effort="medium", max_tokens=16000)
    final = out.plan_corrige.strip() if out.verdict != "ok" and out.plan_corrige.strip() else plan
    after = plan_problems(final, profile)
    return final, {"problemes_initiaux": before, "critiques": out.critiques, "refait": final != plan,
                   "restants": after}


def revise_plan(ctx: Context, old: dict) -> int | None:
    """Damien a demandé une correction du plan trimestriel : nouvelle version tout de suite (pas le lendemain)."""
    from ..db import SUPERSEDED

    cur = ctx.db.get_proposal(old["id"])
    if not cur or cur["status"] != REVISION:
        return None
    profile = get_profile(ctx.db)
    data = {
        "rendez_vous": leads.summary(ctx.db, ctx.today),
        "visibilite_ia": ai_visibility.summary(ctx.db),
        "autorite": authority.for_agents(ctx.db),
        "contenus": content_inventory.brief_for_agents(ctx.db),
        "concurrents": competitor_watch.for_agents(ctx.db),
        "technique": tech_crawl.summary(json.loads(ctx.db.get_kv(tech_crawl.SNAPSHOT_KEY) or "null")),
        "tes_derniers_rapports": history(ctx)[:2],
    }
    out = ctx.llm.structured(
        system=ctx.system_prompt(AGENT),
        prompt=(f"Nous sommes le {ctx.today.isoformat()}. Damien a demandé une correction de ton plan trimestriel. "
                "Réécris-le en entier en suivant son retour à la lettre et les « Exigences du plan trimestriel » de "
                "tes consignes. Garde ce qui était juste (chiffres, constats) ; change la vitesse et l'ambition.\n\n"
                + profile_block(profile) + "\n\n## Ton plan précédent\n" + cur["payload"].get("plan", "")
                + "\n\n## Retour de Damien\n" + (cur.get("feedback") or "")
                + "\n\n## Données\n" + json.dumps(data, ensure_ascii=False, default=str)[:30000]),
        schema=PlanRevision, effort="high", max_tokens=16000)
    plan, contre = challenge_plan(ctx, out.plan, cur.get("feedback") or "")
    ctx.db.set_status(cur["id"], SUPERSEDED)
    pid = ctx.db.add_proposal(
        agent=AGENT, kind="strategy_update", run_id=ctx.run_id, dedup_key="plan", parent_id=cur["id"],
        title="Plan SEO trimestriel : proposition (v. corrigée)", summary=out.justification,
        payload={"plan": plan, "contre_verification": contre, "ancien_plan": ctx.db.get_kv("seo_plan"),
                 "justification": out.justification,
                 "changements": out.changements, "plan_refuse": cur["payload"].get("plan", ""),
                 "retour_damien": cur.get("feedback") or ""})
    ctx.log(f"SEO Director : plan corrigé #{pid}")
    return pid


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
                "article_draft": content_writer.revise_article, "tech_fix": technical_seo.revise_alts,
                "tech_bundle": tech_api.revise, "strategy_update": revise_plan}
    for old in reversed(ctx.db.list_proposals(status=REVISION)):
        reviser = revisers.get(old["kind"])
        if reviser and step(f"correction #{old['id']}", reviser, ctx, old):
            done.append(f"Correction de « {old['title']} » selon ton retour")

    # 2. Mesure d'impact des actions passées
    measured = step("Mesure d'impact", impact.track, ctx.db, ctx.gsc, ctx.settings.site_url, ctx.today) or []
    if measured:
        done.append(f"{len(measured)} mesure(s) d'impact à 14/28 jours")

    # 3. Observer (dont le relevé hebdomadaire de visibilité dans les IA)
    if ctx.ai_engines and get_profile(ctx.db).get("visibilite_ia", True) and ai_visibility.is_due(ctx.db, ctx.today):
        if step("Visibilité IA", ai_visibility.run_panel, ctx.db, ctx.ai_engines, ctx.today,
                get_profile(ctx.db).get("concurrents") or [], ctx.log):
            done.append(f"Relevé de visibilité IA ({', '.join(e.name for e in ctx.ai_engines)})")
    done += step("GA4 / cal.com", extras.collect_daily, ctx) or []
    done += step("Bing / indexation Google", extras.collect_weekly, ctx) or []
    done += step("Contrôle technique", technical_seo.daily_check, ctx) or []
    done += step("Inventaire du contenu", content_inventory.collect, ctx) or []
    done += step("Veille Google", google_watch.collect, ctx) or []
    done += step("Conversion (Clarity, mesure des tests)", conversion.daily, ctx) or []
    # Tâches hebdomadaires coûteuses : une seule par passage, les autres attendent le lendemain.
    # Au premier lancement elles s'étalent donc sur plusieurs jours au lieu de tout payer le même jour.
    heavy = [("Veille concurrents", competitor_watch.run, lambda: competitor_watch.is_due(ctx.db, ctx.today)),
             ("Autorité", authority.run, lambda: authority.is_due(ctx.db, ctx.today)),
             ("Conversion", conversion.run, lambda: conversion.is_due(ctx.db, ctx.today)),
             ("Calibrage du Relecteur Google", google_rules.calibrate_existing, lambda: google_rules.baseline_due(ctx))]
    due = [h for h in heavy if step(f"{h[0]} (échéance)", h[2])]
    max_heavy = ctx.settings.max_heavy_tasks_per_run
    for name, fn, _ in due[:max_heavy]:
        done += step(name, fn, ctx) or []
    if due[max_heavy:]:
        done.append("Reporté à demain pour étaler les coûts : " + ", ".join(h[0] for h in due[max_heavy:]))
    analysis = step("SEO Analyst (collecte)", seo_analyst.collect, ctx)
    analyst_report = step("SEO Analyst (analyse)", seo_analyst.report, ctx, analysis) if analysis else None

    # 4. Rédaction des briefs validés par Damien
    ids = step("Content Writer", content_writer.write_from_approved_briefs, ctx, 2) or []
    if ids:
        done.append(f"{len(ids)} article(s) rédigé(s) à partir de tes briefs validés")
    done += step("Après publication", content_writer.after_publication, ctx) or []
    done += step("Rythme éditorial", content_strategist.keep_pipeline, ctx, analysis) or []

    # 5. Le Director enquête et décide
    weekly = is_planning_day(ctx)
    investigation = step("SEO Director (enquête)", investigate, ctx, analysis, analyst_report, weekly)
    diagnostic, missions = investigation if investigation else ({}, [])
    if (diagnostic.get("nouveau_plan") or "").strip() and not ctx.db.has_open_dedup("plan"):
        challenged = step("Contradicteur du plan", challenge_plan, ctx, diagnostic["nouveau_plan"])
        plan, contre = challenged if challenged else (diagnostic["nouveau_plan"], None)
        ctx.db.add_proposal(
            agent=AGENT, kind="strategy_update", run_id=ctx.run_id, dedup_key="plan",
            title="Plan SEO trimestriel : proposition", summary=diagnostic.get("justification_plan", ""),
            payload={"plan": plan, "contre_verification": contre, "ancien_plan": ctx.db.get_kv("seo_plan"),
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
        "mode": "plan d'action hebdomadaire" if weekly else "contrôle quotidien",
        "objectifs": objectives(get_profile(ctx.db)),
        "tes_derniers_rapports": history(ctx)[:2],
        "prevu_contre_reel": calibration(ctx),
        "rendez_vous": leads.summary(ctx.db, ctx.today),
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
                   "Reprends le `score_priorite` des missions dans tes actions prioritaires. En contrôle quotidien "
                   "sans fait nouveau, fais très court : une phrase de situation, aucune rubrique remplie pour le "
                   "principe. Remplis `apprentissages` uniquement à partir de `prevu_contre_reel`.\n\n" + json.dumps(material, ensure_ascii=False, indent=1),
            schema=DirectorDaily, effort="high" if weekly else "medium", max_tokens=16000,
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
    if weekly and investigation:
        ctx.db.set_kv(PLANNING_KEY, ctx.today.isoformat())
    _remember(ctx, report, diagnostic, missions, weekly)
    return {
        "mode": "plan hebdo" if weekly else "contrôle quotidien",
        "director": report.model_dump() if report else None,
        "diagnostic": diagnostic,
        "missions": missions,
        "analyst": analyst_report.model_dump() if analyst_report else None,
        "done": done,
        "errors": errors,
    }

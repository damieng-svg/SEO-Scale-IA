"""Content Strategist : un brief ne se rédige qu'après enquête (Google, pages classées, nos pages, volumes),
en partant de l'inventaire du contenu, de ce qui amène des rendez-vous et des questions où les IA nous ignorent."""
from __future__ import annotations

import json
import re
import unicodedata

from urllib.parse import urlparse

from .. import content_inventory, google_rules, keywords, leads, tech_crawl
from ..analysis import Analysis, normalize
from ..db import SUPERSEDED
from . import competitor_watch
from .base import Context
from .legal_reviewer import review
from .schemas import ContentBrief
from .tools import LIRE_PAGE, SEARCH_CONSOLE, lire_page_handler, search_console_handler, strict_schema, tool

AGENT = "content_strategist"
FINISH = "rendre_brief"
MAX_VOLUME_KEYWORDS = 40

VOLUMES = tool(
    "volumes_recherche",
    "Volumes de recherche mensuels Google France (DataForSEO). Payant et plafonné : regroupe en UN appel tous "
    "les mots-clés à vérifier (40 au plus). Les résultats déjà connus sont gratuits (cache 30 jours).",
    {"mots_cles": {"type": "array", "items": {"type": "string"}}},
    ["mots_cles"],
)


SERP = tool(
    "page_google",
    "La vraie page de résultats Google France pour une requête (DataForSEO) : les 10 premiers résultats, les "
    "« Autres questions posées » et la réponse IA de Google avec les sites qu'elle cite. Un seul appel par brief, "
    "sur le mot-clé principal. Si indisponible, utilise web_search.",
    {"requete": {"type": "string"}},
    ["requete"],
)
TITLE_MAX, META_MAX = 60, 155


def keyword_key(keyword: str) -> str:
    k = unicodedata.normalize("NFKD", keyword.lower()).encode("ascii", "ignore").decode()
    return "brief:" + re.sub(r"[^a-z0-9]+", "-", k).strip("-")


def _volumes_handler(ctx: Context):
    calls = {"n": 0}

    def volumes_recherche(args: dict):
        if calls["n"] >= 2:
            return {"refus": "Deux appels maximum par brief : travaille avec ce que tu as."}
        calls["n"] += 1
        vols = keywords.volumes(ctx, (args.get("mots_cles") or [])[:MAX_VOLUME_KEYWORDS])
        return {"volumes": {k: v.get("volume") for k, v in vols.items()},
                "budget": keywords.budget(ctx.db, ctx.settings, ctx.today)}
    return volumes_recherche


def _serp_handler(ctx: Context):
    calls = {"n": 0}

    def page_google(args: dict):
        if calls["n"] >= 1:
            return {"refus": "Une seule page Google par brief : utilise web_search pour le reste."}
        calls["n"] += 1
        return keywords.serp(ctx, args.get("requete") or "")
    return page_google


def _context_block(ctx: Context, analysis: Analysis | None) -> str:
    snap = json.loads(ctx.db.get_kv(tech_crawl.SNAPSHOT_KEY) or "null")
    pipeline = ctx.db.list_proposals(status=["pending", "approved", "needs_revision", "applied"], kind="content_brief",
                                     limit=50)
    data = {
        "urls_existantes": [u for u, _ in tech_crawl.ok_pages(snap["pages"])] if snap else ctx.site.sitemap_urls(),
        "pages_qui_vendent": (snap or {}).get("maillage", {}).get("pages_qui_vendent", []),
        "briefs_deja_en_cours_ou_faits": [p["payload"].get("mot_cle_principal") for p in pipeline],
        "rendez_vous": leads.summary(ctx.db, ctx.today),
        **content_inventory.brief_for_agents(ctx.db),
        "veille_concurrents": {k: v for k, v in competitor_watch.for_agents(ctx.db).items()
                               if k in ("disponible", "opportunites", "trous", "ia_sans_nous")},
    }
    if analysis:
        data |= {"requetes_position_4_20": analysis.striking_distance, "cannibalisation": analysis.cannibalisation,
                 "requetes_en_recul": analysis.position_drops}
    return json.dumps(data, ensure_ascii=False)


def _investigate(ctx: Context, task: str, analysis: Analysis | None) -> ContentBrief:
    prompt = (
        f"{task}\n\n## Données\n{_context_block(ctx, analysis)}\n\n"
        "## Méthode\n"
        "1. Vérifie dans l'inventaire si une page existante répond déjà à la requête : si oui, c'est une mise à "
        "jour (ou une fusion), pas un nouveau contenu.\n"
        "2. Regarde la vraie page Google du mot-clé principal (page_google, un appel ; sinon web_search) et lis "
        "les 2 ou 3 premiers résultats (lire_page) : format, longueur, sous-sujets. Les « autres questions » et "
        "la réponse IA de Google nourrissent sous-sujets, questions_ia et passages citables ; note dans serp les "
        "sites cités par la réponse IA.\n"
        "3. Si besoin, interroge la Search Console et vérifie les volumes (volumes_recherche, un seul appel groupé).\n"
        "4. Pour une mise à jour, lis la page actuelle : dis ce qui marche déjà (a_garder, avec ses requêtes), ce "
        "qui manque (a_ajouter) et ce qui est daté ou dilue (a_retirer).\n"
        "5. Pose 2 ou 3 questions_pour_damien : ce que lui seul sait (cas réel, chiffre, avis) et qui rendra le "
        "contenu impossible à copier. N'invente aucune preuve : un chiffre non sourcé devient une question.\n"
        f"6. Rends le brief complet avec {FINISH}, en commençant par en_bref (décision en 30 secondes)."
    )
    finish = tool(FINISH, "Rends le brief complet.",
                  **{k: v for k, v in strict_schema(ContentBrief).items() if k in ("properties", "required")})
    out = ctx.llm.run_agent(
        system=_system(ctx), prompt=prompt, tools=[SEARCH_CONSOLE, LIRE_PAGE, VOLUMES, SERP, finish],
        handlers={"search_console": search_console_handler(ctx), "lire_page": lire_page_handler(ctx),
                  "volumes_recherche": _volumes_handler(ctx), "page_google": _serp_handler(ctx)},
        finish_tool=FINISH, max_turns=14, effort="high", web_search=True)
    return ContentBrief.model_validate(out)


def _system(ctx: Context) -> str:
    return ctx.system_prompt(AGENT) + "\n\n" + google_rules.for_prompt(ctx.db)


def _label(brief: ContentBrief) -> str:
    return {"mise_a_jour": "Mise à jour", "page_matiere": "Page matière"}.get(brief.type, "Nouvel article")


def _matter_allowed(ctx: Context, brief: ContentBrief) -> str | None:
    """Règle de Damien : une page par matière seulement si le volume de recherche le justifie."""
    if brief.type != "page_matiere":
        return None
    if brief.volume_mensuel >= content_inventory.MIN_MATTER_VOLUME:
        return None
    vols = keywords.volumes(ctx, [brief.mot_cle_principal])
    v = (vols.get(brief.mot_cle_principal.lower()) or {}).get("volume")
    if v is not None and v >= content_inventory.MIN_MATTER_VOLUME:
        return None
    return (f"Page matière « {brief.mot_cle_principal} » écartée : volume {v if v is not None else 'inconnu'} "
            f"< {content_inventory.MIN_MATTER_VOLUME} recherches/mois.")


def _path(url: str) -> str:
    u = urlparse(url.strip())
    return (u.path or "/").rstrip("/") or "/"


def _site_facts(ctx: Context) -> tuple[list[str], list[str], list[dict]]:
    """URLs existantes, pages qui vendent, inventaire (url + requête principale)."""
    snap = _snapshot(ctx)
    if snap:
        urls = [u for u, _ in tech_crawl.ok_pages(snap["pages"])]
        money = snap.get("maillage", {}).get("pages_qui_vendent", [])
    else:
        try:
            urls = ctx.site.sitemap_urls()
        except Exception:  # noqa: BLE001
            urls = []
        money = []
    inv = (content_inventory.latest(ctx.db).get("inventaire") or {}).get("pages", [])
    return urls, money, inv


def _snapshot(ctx: Context) -> dict | None:
    return json.loads(ctx.db.get_kv(tech_crawl.SNAPSHOT_KEY) or "null")


BUSINESS_WORDS = ("rendez-vous", "rdv", "reserv", "réserv", "analyse offerte", "contact", "conversion", "demande")


def _google_checks(ctx: Context, brief: ContentBrief, add) -> None:
    """Règles de Google vérifiables sans IA (voir google_rules.RULES, application « code »)."""
    g = lambda rule, msg, **kw: add("google:" + rule, f"Règle Google « {rule} » : {msg}", **kw)  # noqa: E731
    snap = _snapshot(ctx)
    own = _path(brief.url_existante) if brief.url_existante else None
    others = {u: pg for u, pg in (snap or {}).get("pages", {}).items() if _path(u) != own}
    if any((pg.get("title") or "").strip().lower() == brief.title.strip().lower() for pg in others.values()):
        g("titre-descriptif", "le title est identique à celui d'une autre page du site.")
    if any((pg.get("meta") or "").strip().lower() == brief.meta_description.strip().lower() for pg in others.values()):
        g("meta-unique", "la meta description est identique à celle d'une autre page.")
    rep = google_rules.repeated_words(brief.title)
    if rep:
        g("titre-bourrage", f"mot(s) répété(s) dans le title : {', '.join(rep)}.")
    exa = google_rules.exaggerations(brief.title + " " + brief.h1)
    if exa:
        g("titre-exageration", f"exagération dans le titre : {', '.join(exa)}.")
    if not brief.h1.strip():
        g("titre-h1", "pas de H1 prévu.")
    elif not set(google_rules.words(brief.h1)) & set(google_rules.words(brief.title)):
        g("titre-h1", "le H1 et le title ne parlent pas de la même chose (Google réécrirait le title).")
    if not [x for x in brief.apport_original if x.strip()]:
        g("utile-original", "aucun apport original : qu'apporte-t-on que les pages classées n'ont pas ?")
    if not brief.preuve_unique.strip():
        g("angle-preuve-vecue", f"aucune preuve vécue pour porter ce {brief.format_editorial.replace('_', ' ')} : "
                                "sur quelle expérience, quel test ou quelle donnée de SEO Scale repose l'article ? "
                                "Sinon, pose la question à Damien.")
    generic = google_rules.generic_format(brief.title + " | " + brief.h1)
    own = re.search(r"\b(nos|notre|j.ai|teste|audits?|chez ma[iî]tre|retour d|cas reel|mesure)", google_rules._ascii(
        brief.title + " " + brief.h1))
    if generic and not own and brief.type != "page_matiere":
        g("angle-experience", f"format « base de connaissance » ({', '.join(generic)}) : reconstruis le titre et le "
                              "plan autour de notre expérience (essai, retour d'expérience, test, étude de cas), ou "
                              "montre que la liste vient de nos cas (ex. « 7 erreurs vues dans nos audits »).")
    if not brief.auteur.strip():
        g("eeat-qui", "aucun auteur identifié pour la signature et la bio.")
    if not brief.sources:
        g("eeat-sources", "aucune source citée pour les faits.")
    if not brief.medias or any(not m.alt.strip() for m in brief.medias):
        g("medias", "il faut au moins un visuel utile, chacun avec un texte alternatif.")
    generic = [l.ancre for l in brief.liens_sortants if l.ancre.strip().lower() in google_rules.GENERIC_ANCHORS]
    if generic:
        g("liens-ancres", f"ancre(s) non descriptive(s) : {', '.join(generic)}.")
    if len(brief.plan) < 3:
        g("structure-lisible", "plan trop court pour des intertitres clairs.")
    if brief.type == "mise_a_jour" and not brief.changements_significatifs:
        g("fraicheur-dates", "mise à jour sans changement significatif listé : la date ne doit pas changer pour rien.")
    if not any(w in brief.critere_succes_j28.lower() for w in BUSINESS_WORDS):
        g("mesure-business", "le critère de succès doit inclure un résultat business (réservations, rendez-vous).")
    if brief.type == "page_matiere":
        mine = brief.plan + brief.sous_sujets_obligatoires
        for p in ctx.db.list_proposals(status=["pending", "approved", "applied"], kind="content_brief", limit=100):
            pl = p["payload"]
            if pl.get("type") == "page_matiere" and pl.get("mot_cle_principal") != brief.mot_cle_principal and \
                    google_rules.similarity(mine, pl.get("plan", []) + pl.get("sous_sujets_obligatoires", [])) >= 0.6:
                g("spam-porte", f"plan trop proche de la page matière « {pl.get('mot_cle_principal')} » : "
                                "ce serait une page porte d'entrée.", bloquant=True)
                break


def check_brief(ctx: Context, brief: ContentBrief) -> list[dict]:
    """Contrôle gratuit avant envoi. corrigeable = l'agent peut le corriger ; bloquant = brief écarté si ça reste."""
    urls, money, inv = _site_facts(ctx)
    pb: list[dict] = []

    def add(code, msg, corrigeable=True, bloquant=False):
        pb.append({"code": code, "message": msg, "corrigeable": corrigeable, "bloquant": bloquant})

    if len(brief.title) > TITLE_MAX:
        add("title_long", f"Title de {len(brief.title)} caractères (max {TITLE_MAX}).")
    if len(brief.meta_description) > META_MAX:
        add("meta_longue", f"Meta description de {len(brief.meta_description)} caractères (max {META_MAX}).")
    if not brief.cta.strip():
        add("sans_cta", "Aucun appel à l'action (réservation de l'analyse offerte).")
    if money:
        money_paths = {_path(u) for u in money}
        if not any(_path(l.url) in money_paths for l in brief.liens_sortants):
            add("sans_lien_vente", "Aucun lien vers une page qui vend : " + ", ".join(money) + ".")
    known = {_path(u) for u in urls}
    if brief.type == "mise_a_jour":
        if not brief.url_existante.strip():
            add("url_manquante", "Mise à jour sans URL de la page à modifier.", bloquant=True)
        elif known and _path(brief.url_existante) not in known:
            add("url_inconnue", f"{brief.url_existante} n'existe pas sur le site (ou ne répond pas en 200).",
                bloquant=True)
        if not brief.a_garder:
            add("a_garder_vide", "Mise à jour sans « à garder » : dis ce qui marche déjà sur la page.")
    else:
        kw = normalize(brief.mot_cle_principal)
        owner = next((r for r in inv if r.get("requete_principale") and normalize(r["requete_principale"]) == kw), None)
        if owner:
            add("deja_couverte", f"« {brief.mot_cle_principal} » est déjà la requête principale de {owner['url']} : "
                                 "fais une mise à jour de cette page plutôt qu'un nouveau contenu.", bloquant=True)
    _google_checks(ctx, brief, add)
    if not 1 <= len(brief.questions_pour_damien) <= 3:
        add("questions", "Il faut 2 ou 3 questions pour Damien (pas plus).")
    if brief.volume_mensuel < 0:
        add("volume_inconnu", "Volume de recherche inconnu : le gain attendu est une estimation.", corrigeable=False)
    for x in brief.preuves:
        if re.search(r"\d", x) and not any(t in normalize(x) for t in ("etude de cas", "offre", "garantie")):
            add("preuve_a_confirmer", f"Preuve chiffrée à confirmer par toi avant rédaction : « {x} ».",
                corrigeable=False)
    return pb


def _fix(ctx: Context, brief: ContentBrief, problems: list[dict]) -> ContentBrief:
    prompt = ("Ton brief a échoué au contrôle automatique. Corrige uniquement ces points, garde tout le reste "
              "identique.\n\n" + "\n".join(f"- {p['message']}" for p in problems)
              + "\n\nBrief :\n" + json.dumps(brief.model_dump(), ensure_ascii=False))
    return ctx.llm.structured(system=_system(ctx), prompt=prompt, schema=ContentBrief, effort="medium",
                              max_tokens=16000)


def _legal(ctx: Context, brief: ContentBrief) -> dict:
    return review(ctx, "brief de contenu (avant rédaction : angle, titre, title, meta, appel à l'action, preuves)", {
        "titre": brief.titre, "angle": brief.angle, "title": brief.title, "meta_description": brief.meta_description,
        "cta": brief.cta, "preuves": brief.preuves, "en_bref": brief.en_bref})


def _store(ctx: Context, brief: ContentBrief, *, key: str, summary: str, mission: dict | None = None,
           parent_id: int | None = None, suffix: str = "") -> int | None:
    refused = _matter_allowed(ctx, brief)
    if refused:
        ctx.log("Content Strategist : " + refused)
        return None
    problems = check_brief(ctx, brief)
    revue = google_rules.review(ctx, "brief de contenu (avant rédaction)", brief.model_dump(),
                                keyword=brief.mot_cle_principal)
    to_fix = [p for p in problems if p["corrigeable"]] + google_rules.to_fix(revue)
    if to_fix:
        brief = _fix(ctx, brief, to_fix)
        problems = check_brief(ctx, brief)
        failed = google_rules.must_fix(revue)
        if failed:  # contre-vérification des seuls points corrigés
            revue = google_rules.apply_recheck(revue, google_rules.review(
                ctx, "brief corrigé", brief.model_dump(), only=[c["regle_id"] for c in failed], previous=failed))
    blocking = [p for p in problems if p["bloquant"]]
    if blocking:
        ctx.log(f"Content Strategist : brief « {brief.mot_cle_principal} » écarté au contrôle : "
                + " ".join(p["message"] for p in blocking))
        return None
    compliance = _legal(ctx, brief)
    remaining = {p["code"] for p in problems}
    controle = {"regles_verifiees": len(google_rules.all_rules(ctx.db)),
                "corrigees_automatiquement": [p["message"] for p in to_fix if p["code"] not in remaining],
                "revue": revue}
    payload = brief.model_dump() | {"alertes": [p["message"] for p in problems], "controle_google": controle} | (
        {"mission": mission} if mission else {})
    return ctx.db.add_proposal(
        agent=AGENT, kind="content_brief", run_id=ctx.run_id, dedup_key=key,
        title=f"{_label(brief)} : {brief.titre}{suffix}", summary=summary, payload=payload, parent_id=parent_id,
        compliance=compliance)


def mission_brief(ctx: Context, mission: dict, analysis: Analysis | None = None) -> int | None:
    """Mission confiée par le SEO Director : un brief sur une requête précise, avec son enjeu business."""
    key = keyword_key(mission.get("requete") or mission.get("cible", ""))
    if ctx.db.has_open_dedup(key):
        ctx.log(f"Content Strategist : mission « {mission.get('requete')} » ignorée (déjà en cours).")
        return None
    brief = _investigate(ctx, "Le SEO Director te confie une mission : prépare le brief.\n\n"
                              f"Mission : {json.dumps(mission, ensure_ascii=False)}", analysis)
    pid = _store(ctx, brief, key=key, summary=mission.get("justification_business") or brief.justification,
                 mission=mission)
    if pid:
        ctx.log(f"Content Strategist : brief #{pid} « {brief.mot_cle_principal} »")
    return pid


def keep_pipeline(ctx: Context, analysis: Analysis | None = None) -> list[str]:
    """Rythme fixé par Damien (profil « articles par semaine ») : le Strategist choisit lui-même les sujets.

    Sur 7 jours glissants, il faut autant de briefs de nouveaux articles que le rythme (les briefs refusés ne
    comptent pas : la place se libère). Un brief automatique par jour au plus, pour étaler le coût et la
    validation de Damien.
    """
    from ..profile import get_profile
    from datetime import timedelta

    target = int(get_profile(ctx.db).get("articles_par_semaine") or 0)
    if target <= 0:
        return []
    since = (ctx.today - timedelta(days=7)).isoformat()
    recent = [p for p in ctx.db.list_proposals(kind="content_brief", limit=200)
              if p["created_at"][:10] >= since and p["status"] not in ("rejected", SUPERSEDED)
              and p["payload"].get("type") == "nouvel_article"]
    if len(recent) >= target or any(p["created_at"][:10] == ctx.today.isoformat() and
                                    (p["payload"].get("mission") or {}).get("auto") for p in recent):
        return []
    task = (f"Damien veut {target} nouveaux articles par semaine ; il en manque {target - len(recent)} cette "
            "semaine. Choisis toi-même le sujet du prochain NOUVEL article (type nouvel_article), celui qui a le "
            "plus de chances d'amener des analyses offertes ou d'être cité par les IA : questions IA où nous "
            "sommes absents, requêtes en position 4-20 sans page dédiée, trous chez les concurrents, sujets "
            "proches de la décision (choisir une agence, coût, résultats). Jamais un sujet déjà en cours ou déjà "
            "porté par une page (dans ce cas, ce n'est pas un nouvel article). Format d'expérience obligatoire "
            "(essai, retour d'expérience, test, étude de cas, données propres).")
    brief = _investigate(ctx, task, analysis)
    key = keyword_key(brief.mot_cle_principal)
    if ctx.db.has_open_dedup(key):
        return []
    pid = _store(ctx, brief, key=key, summary=brief.justification,
                 mission={"auto": True, "origine": f"rythme de {target} articles par semaine"})
    return [f"Rythme éditorial : nouveau brief « {brief.mot_cle_principal} » ({len(recent) + 1}/{target} "
            "cette semaine)"] if pid else []


def revise_brief(ctx: Context, old: dict) -> int | None:
    brief = _investigate(
        ctx, "Damien t'a demandé de corriger ce brief. Garde ce qui était bon, corrige ce qu'il demande.\n\n"
             f"Brief précédent : {json.dumps(old['payload'], ensure_ascii=False)}\n\nRetour de Damien : {old['feedback']}"
             + _answers_text(old["payload"]),
        None)
    pid = _store(ctx, brief, key=old.get("dedup_key"), summary=old["summary"], mission=old["payload"].get("mission"),
                 parent_id=old["id"], suffix=" (v. corrigée)")
    if pid:
        ctx.db.set_status(old["id"], SUPERSEDED)
    return pid


def _answers_text(payload: dict) -> str:
    rep = payload.get("reponses_damien") or []
    return ("\n\nRéponses de Damien à tes questions (faits réels, à utiliser) :\n"
            + "\n".join(f"- {r['question']} → {r['reponse']}" for r in rep)) if rep else ""


def save_answers(db, pid: int, answers: list[str]) -> None:
    """Réponses facultatives de Damien aux questions du brief, saisies au moment de sa décision."""
    p = db.get_proposal(pid)
    if not p or p["kind"] != "content_brief":
        return
    qs = p["payload"].get("questions_pour_damien") or []
    rep = [{"question": q, "reponse": a.strip()} for q, a in zip(qs, answers) if a and a.strip()]
    if rep:
        db.update_payload(pid, p["payload"] | {"reponses_damien": rep})

"""Autorité (netlinking propre) : faire citer SEO Scale là où Google et les IA vont chercher leurs sources.

Chaque semaine :
- liens entrants vus par Bing (gratuit) : gagnés, perdus ;
- cibles calculées par le code : sites cités par les IA et le résumé IA de Google sur nos questions, sites non
  concurrents du top 10, médias où les concurrents ont été cités ; filtrés (déjà contactés, déjà en lien,
  vendeurs de liens) ;
- une enquête IA (recherche web) qui choisit 3 cibles au plus, écrit l'angle et le message, cherche les mentions
  sans lien et vérifie la cohérence des profils de la marque ; une idée de contenu « aimant » par mois ;
- demande d'avis ou de témoignage aux clients signés depuis 45 jours (sans contrepartie) ;
- suivi : envoyé (« C'est fait »), relance à J+10, résultat (obtenu / refus / sans réponse), lien vu par Bing.
Damien envoie lui-même chaque message : rien ne part tout seul. Aucun achat ni échange de liens.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlparse

from .. import ai_visibility, keywords, leads
from ..db import APPLIED, now_iso
from ..profile import get_profile
from . import competitor_watch
from .base import Context
from .schemas import AuthorityPlan
from .tools import strict_schema, tool

AGENT = "authority"
KIND = "authority_outreach"
KEY = "authority"
REGISTER_KEY = "authority_register"
REVIEWS_KEY = "authority_reviews_asked"
FINISH = "rendre_plan_autorite"
OUR = "seo-avocat.fr"
RECONTACT_DAYS = 180
FOLLOW_UP_DAYS = 10
WEEKLY_MINUTES = 45
SKIP = ("google.", "youtube.", "facebook.", "instagram.", "x.com", "twitter.", "wikipedia.", "reddit.",
        "amazon.", "apple.", "microsoft.", "bing.", "openai.", "chatgpt.", "vertexaisearch.", "cal.com")
LINK_SELLER = re.compile(r"article sponsoris|achat de liens?|acheter (un|des) liens?|vente de liens?|"
                         r"tarifs? (de )?(publication|r[ée]daction|article)|publier un article (invit[ée]|sponsoris)"
                         r"[^.]{0,60}€|plateforme de netlinking|backlinks? (à vendre|pas cher)", re.I)


def _host(url: str) -> str:
    return (urlparse(url if "//" in url else "https://" + url).netloc or url).lower().removeprefix("www.")


def latest(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def register(db) -> dict:
    return json.loads(db.get_kv(REGISTER_KEY) or "{}")


def _save_register(db, reg: dict) -> None:
    db.set_kv(REGISTER_KEY, json.dumps(reg, ensure_ascii=False))


def is_due(db, today: date) -> bool:
    last = latest(db).get("jour")
    return not last or date.fromisoformat(last) <= today - timedelta(days=3)  # 2 fois par semaine (Damien, 12/12)


# ---- A. Liens entrants ----

GSC_LINKS_KEY = "gsc_links_import"
DOMAIN = re.compile(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)/?$", re.I)


def import_gsc_links(db, content: bytes, today: str) -> int:
    """Export « Liens > Principaux sites d'origine des liens » de la Search Console (CSV, ou zip qui en contient).

    Colonnes tolérées : la première qui ressemble à un domaine, la suivante numérique = nombre de pages."""
    import csv
    import io
    import zipfile

    texts = []
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            texts = [z.read(n).decode("utf-8-sig", "replace") for n in z.namelist() if n.lower().endswith(".csv")]
    else:
        texts = [content.decode("utf-8-sig", "replace")]
    found: dict[str, int] = {}
    for text in texts:
        sample = text[:2000]
        delim = ";" if sample.count(";") > sample.count(",") else ("\t" if "\t" in sample else ",")
        for row in csv.reader(io.StringIO(text), delimiter=delim):
            cells = [c.strip() for c in row]
            dom = next((m.group(1).lower() for c in cells if (m := DOMAIN.match(c))), None)
            if not dom or OUR in dom:
                continue
            n = next((int(c.replace(" ", "").replace("\u202f", "")) for c in cells
                      if c.replace(" ", "").replace("\u202f", "").isdigit()), 1)
            found[dom] = max(found.get(dom, 0), n)
    if found:
        db.set_kv(GSC_LINKS_KEY, json.dumps({"jour": today, "domaines": found}, ensure_ascii=False))
    return len(found)


def gsc_links(db) -> dict:
    return json.loads(db.get_kv(GSC_LINKS_KEY) or "{}")

def links(ctx: Context, previous: dict) -> dict:
    """Domaines qui nous font un lien : Bing (API) + dernier export Search Console déposé par Damien."""
    now: dict[str, list] = {}
    bing_set: set[str] = set()
    sources = []
    err = None
    bing = getattr(ctx, "bing", None)
    if bing is not None and hasattr(bing, "linking_domains"):
        try:
            now = dict(bing.linking_domains())
            bing_set = set(now)
            sources.append("Bing")
        except Exception as exc:  # noqa: BLE001
            ctx.log(f"Autorité : liens Bing indisponibles ({exc})")
            err = str(exc)[:200]
    g = gsc_links(ctx.db)
    if g.get("domaines"):
        sources.append(f"Search Console (export du {g['jour']})")
        for d, n in g["domaines"].items():
            now.setdefault(d, [{"source": f"https://{d}/", "cible": "", "ancre": f"{n} page(s) selon Google"}])
    if not sources:
        return {"disponible": False} | ({"erreur": err} if err else {})
    before = set((previous.get("liens") or {}).get("domaines", []))
    doms = sorted(now)
    return {"disponible": True, "sources": sources, "domaines": doms, "nombre": len(doms),
            "gagnes": sorted(set(doms) - before) if before else [],
            "perdus": sorted(before - set(doms)) if before else [],
            "vus_par_google_seulement": sorted(set(g.get("domaines", {})) - bing_set) if bing_set else [],
            "detail": {d: now[d][:3] for d in doms[:60]}}


# ---- B. Cibles calculées par le code ------------------------------------------------------------

def candidates(ctx: Context, linking: set[str]) -> list[dict]:
    """Sites où être cité compte : sources des IA sur nos questions, résumé IA de Google, top 10 non concurrent."""
    comp = {v.get("domaine") for v in competitor_watch.latest(ctx.db).get("domaines", {}).values() if v.get("domaine")}
    score: Counter = Counter()
    why: dict[str, list[str]] = {}

    def add(dom: str, pts: int, reason: str):
        if not dom or OUR in dom or dom in comp or dom.startswith(SKIP) or dom in linking:
            return
        score[dom] += pts
        why.setdefault(dom, [])
        if reason not in why[dom] and len(why[dom]) < 4:
            why[dom].append(reason)

    for r in ai_visibility.latest_rows(ctx.db):
        if r.get("famille") == "marque":
            continue
        for src in json.loads(r.get("sources_json") or "[]"):
            add(_host(src.get("url", "")) if "vertexaisearch" not in src.get("url", "") else _host(src.get("title", "")),
                3, f"source de {r['engine']} sur « {r['question'][:70]} »")
    for q, v in json.loads(ctx.db.get_kv(keywords.SERP_CACHE_KEY) or "{}").items():
        for d in (v.get("reponse_ia_google") or {}).get("sources_citees", []):
            add(_host(d), 3, f"cité par le résumé IA de Google sur « {q} »")
        for r in v.get("resultats", []) or []:
            add(_host(r.get("url", "")), 1, f"top 10 Google sur « {q} »")  # médias et annuaires gardés
    reg = register(ctx.db)
    limit = (ctx.today - timedelta(days=RECONTACT_DAYS)).isoformat()
    out = [{"domaine": d, "score": n, "pourquoi": why[d]} for d, n in score.most_common(40)
           if not (reg.get(d, {}).get("contacte_le", "") >= limit)]
    return out[:20]


def quality_gate(ctx: Context, url: str) -> str:
    """Écarte les vendeurs de liens et les sites illisibles. Renvoie la raison du refus, sinon ''."""
    fetch = getattr(ctx.site, "fetch", None)
    if not fetch:
        return ""
    try:
        got = fetch(url)
    except Exception:  # noqa: BLE001
        got = None
    if got is None or got.status >= 400:
        return ""  # site qui bloque les robots : on laisse Damien juger
    if LINK_SELLER.search(got.html or ""):
        return "vend des articles ou des liens (interdit par Google)"
    return ""


# ---- C/D/E/H. Enquête IA ------------------------------------------------------------------------

def _investigate(ctx: Context, cands: list[dict], link_data: dict, monthly: bool) -> AuthorityPlan:
    profile = get_profile(ctx.db)
    comp = competitor_watch.latest(ctx.db)
    names = ", ".join(profile.get("concurrents") or [])
    prompt = (
        "## Cibles calculées (sites où être cité compte pour Google et les IA, déjà filtrés)\n"
        + json.dumps(cands, ensure_ascii=False)
        + "\n\n## Nos liens entrants (Bing)\n" + json.dumps({k: link_data.get(k) for k in ("nombre", "domaines")},
                                                            ensure_ascii=False)
        + "\n\n## Ce que les IA disent de nous et des concurrents\n"
        + json.dumps(ai_visibility.summary(ctx.db), ensure_ascii=False)[:6000]
        + "\n\n## Concurrents\n" + names + " · " + json.dumps(competitor_watch.for_agents(ctx.db).get(
            "vrais_concurrents", []), ensure_ascii=False)
        + "\n\n## Faits réels utilisables pour un angle\n" + json.dumps(
            {"profil": {k: profile.get(k) for k in ("panier", "conversions")},
             "rendez_vous": leads.summary(ctx.db, ctx.today), "positions": comp.get("positions", [])[:5]},
            ensure_ascii=False)[:5000]
        + "\n\n## Ce qui a marché ou pas avec Damien (résultats des contacts, refus de ses cartes)\n"
        + json.dumps(track_record(ctx.db), ensure_ascii=False)[:5000]
        + "\n\n## Méthode\n"
        "0. Tiens compte de ce qui précède : privilégie les types de sites et les angles qui ont obtenu des "
        "mentions, évite ceux qui ne répondent jamais ou que Damien refuse.\n"
        "1. Avec la recherche web, cherche les pages qui parlent de SEO Scale, seo-avocat.fr ou Damien Gendron sans "
        "faire de lien (mentions sans lien), et les médias, podcasts ou événements du monde des avocats qui ont "
        f"invité ou cité ces concurrents : {names}. Ce sont des cibles prouvées.\n"
        "2. Choisis 3 cibles au plus parmi tout cela : celles qui comptent le plus pour Google et les IA "
        "(pertinence, autorité) et où la mention est réaliste. Pour chacune : la page précise, le fait qui la "
        "justifie, un angle appuyé sur un vrai chiffre ou cas de SEO Scale, un message court non commercial que "
        "Damien enverra lui-même, où trouver le contact (jamais d'adresse inventée), le temps pour lui.\n"
        "3. Vérifie la présence et la cohérence de la marque (nom, description, site, Damien Gendron) sur les "
        "profils qui comptent : LinkedIn (entreprise et Damien), fiche Google, annuaires professionnels sérieux, "
        "Malt ou équivalent s'il y en a. Signale ce qui manque ou se contredit.\n"
        + ("4. Ce mois-ci : propose UNE idée de contenu qui attire naturellement des liens, construite sur des "
           "données réelles de SEO Scale (panel IA, positions, cas anonymisés).\n" if monthly else
           "4. Pas d'idée de contenu cette semaine (contenu_aimant = null).\n")
        + f"5. Rends le plan avec {FINISH}.")
    finish = tool(FINISH, "Rends le plan d'autorité de la semaine.",
                  **{k: v for k, v in strict_schema(AuthorityPlan).items() if k in ("properties", "required")})
    out = ctx.llm.run_agent(system=ctx.system_prompt(AGENT), prompt=prompt, tools=[finish], handlers={},
                            finish_tool=FINISH, max_turns=8, effort="medium", web_search=True)
    return AuthorityPlan.model_validate(out)


# ---- Avis et témoignages des clients signés ------------------------------------------------------

def review_requests(ctx: Context) -> list[int]:
    asked = set(json.loads(ctx.db.get_kv(REVIEWS_KEY) or "[]"))
    limit = (ctx.today - timedelta(days=45)).isoformat()
    for r in leads.list_all(ctx.db, limit=500):
        if r["statut"] != "signe" or r["id"] in asked or r["day"] > limit:
            continue
        asked.add(r["id"])
        ctx.db.set_kv(REVIEWS_KEY, json.dumps(sorted(asked)))
        label = " · ".join(x for x in (r.get("matiere"), r.get("ville")) if x) or f"rendez-vous du {r['day']}"
        pid = ctx.db.add_proposal(
            agent=AGENT, kind=KIND, run_id=ctx.run_id, dedup_key=f"authority:avis:{r['id']}",
            title=f"Demander un avis ou un témoignage au cabinet signé ({label})",
            summary="Client signé depuis plus de 45 jours : un avis Google ou un témoignage réel pèse pour Google, "
                    "les IA et les prospects.",
            payload={"type": "avis_client", "minutes": 5, "lead_id": r["id"], "objet": "Votre retour sur notre travail",
                     "message": "Bonjour Maître, cela fait maintenant quelques semaines que nous travaillons ensemble. "
                                "Si vous en êtes satisfait, accepteriez-vous de laisser un avis sur notre fiche Google "
                                "(lien : [à ajouter]) ? Quelques lignes sur ce qui a changé pour votre cabinet suffisent. "
                                "Et si quelque chose ne va pas, dites-le-moi directement. Merci, Damien",
                     "regles": "Aucune contrepartie (interdit par Google), demander à tous les clients de la même "
                               "façon, jamais d'avis rédigé à la place du client. Un témoignage publié sur le site "
                               "demande l'accord écrit du cabinet et le respect de ses règles de communication."})
        return [pid] if pid else []  # un par semaine au plus
    return []


# ---- Suivi ---------------------------------------------------------------------------------------

def mark_sent(db, pid: int, today: str) -> bool:
    p = db.get_proposal(pid)
    if not p or p["kind"] != KIND or p["status"] != "approved":
        return False
    db.set_status(pid, APPLIED, applied_at=now_iso(), apply_result="Envoyé. Relance proposée à J+10 sans réponse.")
    d = p["payload"].get("domaine")
    if d:
        reg = register(db)
        reg[d] = reg.get(d, {}) | {"contacte_le": today, "proposition": pid, "statut": "envoye"}
        _save_register(db, reg)
    return True


def set_result(db, pid: int, result: str, url: str = "", comment: str = "") -> bool:
    if result not in ("obtenu", "refus", "sans_reponse"):
        return False
    p = db.get_proposal(pid)
    if not p or p["kind"] != KIND:
        return False
    db.update_payload(pid, p["payload"] | {"resultat": result, "url_obtenue": url.strip(),
                                           "commentaire_resultat": comment.strip()[:300]})
    d = p["payload"].get("domaine")
    if d:
        reg = register(db)
        reg[d] = reg.get(d, {}) | {"statut": result, "url": url.strip()}
        _save_register(db, reg)
    return True


def follow_ups(db, today: date) -> list[dict]:
    """Envoyés il y a 10 jours ou plus, sans résultat : à relancer (une fois)."""
    out = []
    for p in db.list_proposals(status=APPLIED, kind=KIND, limit=100):
        d = p["payload"]
        if d.get("resultat") or d.get("type") == "avis_client" or not p.get("applied_at"):
            continue
        days = (today - date.fromisoformat(p["applied_at"][:10])).days
        if days >= FOLLOW_UP_DAYS:
            out.append({"id": p["id"], "titre": p["title"], "jours": days})
    return out


def _check_links(ctx: Context, link_data: dict) -> list[str]:
    """Lien apparu chez Bing pour un domaine contacté : résultat « obtenu » automatiquement."""
    got = set(link_data.get("domaines", []))
    done = []
    reg = register(ctx.db)
    for d, r in reg.items():
        if r.get("statut") == "envoye" and d in got and r.get("proposition"):
            src = (link_data.get("detail", {}).get(d) or [{}])[0].get("source", "")
            set_result(ctx.db, r["proposition"], "obtenu", src)
            done.append(f"Lien obtenu : {d}")
    return done


# ---- Apprendre de ses résultats ----------------------------------------------------------------

NO_ANSWER_DAYS = 30


def close_silent(db, today: date) -> list[str]:
    """Sans réponse 30 jours après l'envoi (relance comprise) : noté « sans réponse » pour que l'agent apprenne."""
    done = []
    for p in db.list_proposals(status=APPLIED, kind=KIND, limit=200):
        d = p["payload"]
        if d.get("resultat") or d.get("type") == "avis_client" or not p.get("applied_at"):
            continue
        if (today - date.fromisoformat(p["applied_at"][:10])).days >= NO_ANSWER_DAYS:
            set_result(db, p["id"], "sans_reponse")
            done.append(p["title"])
    return done


def track_record(db) -> dict:
    """Ce qui marche avec Damien : taux d'obtention par type de site, derniers résultats avec leur angle."""
    by_type: dict[str, dict] = {}
    last = []
    for p in db.list_proposals(status=APPLIED, kind=KIND, limit=300):
        d = p["payload"]
        if d.get("type") == "avis_client":
            continue
        t = by_type.setdefault(d.get("type") or "autre", {"envoyes": 0, "obtenus": 0, "refus": 0, "sans_reponse": 0})
        t["envoyes"] += 1
        if d.get("resultat") == "obtenu":
            t["obtenus"] += 1
        elif d.get("resultat") in ("refus", "sans_reponse"):
            t[d["resultat"]] += 1
        if d.get("resultat"):
            last.append({"domaine": d.get("domaine"), "type": d.get("type"), "angle": (d.get("angle") or "")[:160],
                         "resultat": d["resultat"], "commentaire": d.get("commentaire_resultat", "")})
    for t in by_type.values():
        closed = t["obtenus"] + t["refus"] + t["sans_reponse"]
        t["taux_obtention"] = round(t["obtenus"] / closed, 2) if closed else None
    rejected = [{"titre": p["title"], "pourquoi_refuse_par_damien": (p.get("feedback") or "")[:200]}
                for p in db.list_proposals(status="rejected", kind=KIND, limit=10)]
    return {"par_type": by_type, "derniers_resultats": last[:12], "refuses_par_damien": rejected}


# ---- F. Mesure -----------------------------------------------------------------------------------

def contacts(db) -> dict:
    reg = register(db)
    return {"envoyes": sum(1 for r in reg.values() if r.get("statut") == "envoye"),
            "obtenus": sum(1 for r in reg.values() if r.get("statut") == "obtenu")}


def kpis(ctx: Context, link_data: dict) -> dict:
    brand = None
    if ctx.gsc is not None:
        try:
            from ..sources.gsc import period

            start, end = period(28, today=ctx.today)
            rows = ctx.gsc.query(start, end, ["query"], row_limit=200, filters={"query": "seo scale"})
            brand = {"clics_28j": round(sum(r.clicks for r in rows)), "impressions_28j": round(sum(r.impressions for r in rows))}
        except Exception:  # noqa: BLE001
            brand = None
    ai = ai_visibility.summary(ctx.db)
    return {"sites_qui_te_citent": link_data.get("nombre"), "recherches_de_marque": brand,
            "part_de_voix_ia": (ai.get("dernier") or {}).get("part_de_voix") if ai.get("disponible") else None,
            "contacts": contacts(ctx.db)}


# ---- Semaine -------------------------------------------------------------------------------------

def run(ctx: Context, force: bool = False) -> list[str]:
    if not force and not is_due(ctx.db, ctx.today):
        return []
    previous = latest(ctx.db)
    link_data = links(ctx, previous)
    done = _check_links(ctx, link_data) if link_data.get("disponible") else []
    done += [f"Sans réponse après {NO_ANSWER_DAYS} jours : {t}" for t in close_silent(ctx.db, ctx.today)]
    cands = candidates(ctx, set(link_data.get("domaines", [])))
    monthly = (previous.get("dernier_contenu_aimant") or "") < (ctx.today - timedelta(days=28)).isoformat()
    plan = _investigate(ctx, cands, link_data, monthly).model_dump()
    created, refused, minutes = [], [], 0
    reg = register(ctx.db)
    limit = (ctx.today - timedelta(days=RECONTACT_DAYS)).isoformat()
    comp = {v.get("domaine") for v in competitor_watch.latest(ctx.db).get("domaines", {}).values()}
    for t in sorted(plan["cibles"], key=lambda t: -(t["pertinence"] * 2 + t["autorite"] + t["probabilite"]))[:3]:
        dom = _host(t["domaine"] or t["url"])
        if (dom in comp or OUR in dom or dom in set(link_data.get("domaines", []))
                or reg.get(dom, {}).get("contacte_le", "") >= limit):
            continue
        reason = quality_gate(ctx, t["url"] or f"https://{dom}/")
        if reason:
            refused.append({"domaine": dom, "raison": reason})
            continue
        if minutes + min(t["minutes"], 20) > WEEKLY_MINUTES:
            break
        minutes += min(t["minutes"], 20)
        score = t["pertinence"] * 2 + t["autorite"] + t["probabilite"]
        pid = ctx.db.add_proposal(
            agent=AGENT, kind=KIND, run_id=ctx.run_id, dedup_key=f"authority:{dom}",
            title=f"{'Demander un lien' if t['type'] == 'mention_sans_lien' else 'Être cité'} : {t['nom']}",
            summary=f"{t['pourquoi']} · {min(t['minutes'], 20)} min pour toi",
            payload=t | {"domaine": dom, "minutes": min(t["minutes"], 20), "score": score})
        if pid:
            created.append(pid)
    created += review_requests(ctx)
    data = {"jour": ctx.today.isoformat(), "liens": {k: v for k, v in link_data.items() if k != "detail"} | {
                "detail": link_data.get("detail", {})},
            "candidats": cands, "plan": plan, "refuses": refused, "propositions": created,
            "kpis": kpis(ctx, link_data),
            "dernier_contenu_aimant": ctx.today.isoformat() if plan.get("contenu_aimant") else previous.get(
                "dernier_contenu_aimant", "")}
    ctx.db.set_kv(KEY, json.dumps(data, ensure_ascii=False))
    return done + [f"Autorité : {len(created)} opportunité(s) proposée(s)"
                   + (f", {len(refused)} vendeur(s) de liens écarté(s)" if refused else "")]


def for_agents(db) -> dict:
    d = latest(db)
    if not d:
        return {"disponible": False}
    return {"semaine": d["jour"], "synthese": d["plan"].get("synthese"), "kpis": d.get("kpis"),
            "liens_gagnes": d["liens"].get("gagnes"), "liens_perdus": d["liens"].get("perdus"),
            "profils_marque_a_corriger": [p for p in d["plan"].get("profils_marque", []) if p["etat"] != "ok"],
            "contenu_aimant": d["plan"].get("contenu_aimant")}

from datetime import date
import html
from urllib.parse import urlparse
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from seo_platform import publisher
from seo_platform.analysis import analyze
from seo_platform.config import Settings
from seo_platform.db import Database
from seo_platform.demo import SITE, FakeLLM, FakeSearchConsole, FakeSite
from seo_platform.runner import build_context, run_once
from seo_platform.sources.gsc import Row
from seo_platform.sources.webflow import Webflow
from seo_platform.web.app import create_app


@pytest.fixture
def env(tmp_path):
    settings = Settings(database_path=str(tmp_path / "t.db"), dashboard_password="pw", run_token="tok", site_url=SITE)
    db = Database(settings.database_path)
    llm = FakeLLM()

    def factory():
        return build_context(settings, db, llm=llm, gsc=FakeSearchConsole(), site=FakeSite())

    return settings, db, llm, factory


def test_analyze_detects_opportunities():
    cur = [
        Row(["agence seo avocat", SITE], 25, 1800, 0.014, 2.8),
        Row(["référencement avocat", SITE + "blog/x"], 2, 1300, 0.0015, 22.0),
        Row(["seo avocat", SITE], 10, 900, 0.011, 9.0),
        Row(["seo avocat", SITE + "blog/x"], 1, 400, 0.002, 14.0),
        Row(["seo scale", SITE], 5, 70, 0.07, 2.5),
    ]
    prev = [Row(["seo avocat", SITE], 20, 800, 0.025, 5.0)]
    a = analyze(cur, prev)
    assert [q["query"] for q in a.striking_distance] == ["seo avocat"]  # 22 > 20, marque exclue
    assert a.low_ctr_pages[0]["path"] == "/"
    assert a.position_drops[0]["query"] == "seo avocat"
    assert a.cannibalisation[0]["query"] == "seo avocat"
    assert a.current.clicks == 43


def test_analysis_groups_variants_families_and_noise():
    from seo_platform.analysis import family, normalize

    assert normalize("Référencement avocats") == normalize("referencement avocat")
    assert family("agence seo avocat") == "commerciale"
    assert family("agence référencement angoulême") == "hors_cible"
    cur = [
        Row(["référencement avocat", SITE + "blog/x"], 1, 700, 0.0014, 29.0),
        Row(["referencement avocat", SITE + "blog/x"], 2, 300, 0.0066, 22.0),
        Row(["consultant seo avocat", SITE], 1, 40, 0.02, 12.0),
        Row(["agence référencement naturel", SITE], 0, 30, 0, 2.0),
    ]
    prev = [Row(["consultant seo avocat", SITE], 1, 40, 0.02, 8.0)]
    daily = [Row([f"2026-11-{d:02d}"], 1, 100, 0.01, 12.0) for d in range(1, 29)]
    a = analyze(cur, prev, daily_current=daily, daily_previous=daily, daily_90=daily)
    ref = next(q for q in a.top_queries if q["query"] == "référencement avocat")
    assert ref["impressions"] == 1000 and ref["variantes"] == ["referencement avocat"]
    assert a.current.impressions == 2800  # totaux par date, requêtes masquées incluses
    assert a.position_drops == [] and a.a_surveiller[0]["confiance"] == "faible"  # 40 impressions = bruit
    fam = {f["famille"]: f for f in a.familles}
    assert fam["hors_cible"]["rapporte"] is False and fam["seo_avocat"]["impressions"] == 1000
    assert a.requetes_cles[3]["requete"] == "référencement avocat" and a.requetes_cles[3]["impressions"] == 1000
    assert a.tendance_hebdo and sum(w["jours"] for w in a.tendance_hebdo) == 28


def test_analyst_report_veille_and_memory(env):
    settings, db, llm, factory = env
    result = run_once(factory())
    assert result["analyst"]["anomalies"][0]["verification"]
    assert db.get_kv("last_veille")
    assert "seo_avocat" in {f["famille"] for f in db.latest_metrics()["familles"]}
    run_once(factory())
    second = [p for name, p in llm.calls if name == "run_agent:rendre_analyse"][-1]
    assert "FLASH QUOTIDIEN" in second and "Le title actuel" in second  # veille hebdo, hypothèses reprises


def test_daily_run_creates_proposals_with_compliance(env):
    settings, db, llm, factory = env
    result = run_once(factory())
    assert result["errors"] == []
    assert result["director"]["titre_du_jour"]
    pending = db.list_proposals(status="pending")
    kinds = {p["kind"] for p in pending}
    assert {"meta_update", "content_brief"} <= kinds
    assert len(pending) <= settings.max_daily_proposals + 6  # tech_fix, autorité, conversion : hors quota (hebdo)
    meta = next(p for p in pending if p["kind"] == "meta_update")
    assert meta["compliance"]["verdict"] == "a_corriger"
    assert db.latest_metrics()["current"]["impressions"] > 0

    # Un second passage ne repropose pas la même chose
    run_once(factory())
    again = db.list_proposals(status="pending")
    assert len([p for p in again if p["kind"] == "meta_update"]) == 1


def test_feedback_loop_brief_to_article_and_revision(env):
    settings, db, llm, factory = env
    run_once(factory())
    brief = db.list_proposals(status="pending", kind="content_brief")[-1]
    db.decide(brief["id"], "approve", "OK")
    run_once(factory())
    assert db.get_proposal(brief["id"])["status"] == "applied"
    article = db.list_proposals(status="pending", kind="article_draft")[0]
    assert article["compliance"]["verdict"] == "a_corriger"

    db.decide(article["id"], "revise", "Retire la phrase sur le meilleur avocat.")
    llm.calls.clear()
    run_once(factory())
    assert db.get_proposal(article["id"])["status"] == "superseded"
    revised = db.list_proposals(status="pending", kind="article_draft")[0]
    assert revised["parent_id"] == article["id"]
    writer_prompt = next(p for name, p in llm.calls if name == "ArticleDraft")
    assert "Retire la phrase" in writer_prompt
    # le retour est aussi injecté dans la mémoire de l'agent
    ctx = factory()
    assert "Retire la phrase" in ctx.system_prompt("content_writer")


def test_dashboard_auth_and_decision(env):
    settings, db, llm, factory = env
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    assert client.get("/").status_code == 401
    auth = ("damien", "pw")
    page = client.get("/", auth=auth)
    assert page.status_code == 200 and "File de validation" in page.text
    meta = db.list_proposals(status="pending", kind="meta_update")[0]
    assert "Agence SEO avocat" in client.get(f"/p/{meta['id']}", auth=auth).text
    r = client.post(f"/p/{meta['id']}/decision", data={"verdict": "approve", "comment": "top"}, auth=auth,
                    follow_redirects=False)
    assert r.status_code == 303
    p = db.get_proposal(meta["id"])
    assert p["status"] == "applied" and "à la main" in p["apply_result"]  # Webflow non configuré
    bad = client.post(f"/p/{meta['id']}/decision", data={"verdict": "revise", "comment": ""}, auth=auth)
    assert bad.status_code == 400
    for path in ("/historique", "/equipe", "/guide"):
        assert client.get(path, auth=auth).status_code == 200
    assert client.post("/api/run", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_publisher_webflow_meta_and_article(env):
    settings, db, llm, factory = env
    settings.webflow_token, settings.webflow_blog_collection_id = "t", "col"
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, request.url.path, request.content))
        if request.url.path == "/v2/sites/site/pages":
            return httpx.Response(200, json={"pages": [{"id": "home", "slug": "", "publishedPath": "/"}],
                                             "pagination": {"total": 1}})
        if request.method == "GET" and request.url.path == "/v2/collections/col/items":
            return httpx.Response(200, json={"items": [{"id": "it1", "fieldData": {"slug": "referencement-avocat"}}]})
        return httpx.Response(200, json={"id": "new"})

    wf = Webflow("t", "site", http=httpx.Client(base_url="https://api.webflow.com/v2",
                                                 transport=httpx.MockTransport(handler)))
    run_once(factory())
    meta = db.list_proposals(status="pending", kind="meta_update")[0]
    msg = publisher.apply(db, settings, db.decide(meta["id"], "approve"), webflow=wf)
    assert "mis à jour" in msg
    assert ("PUT", "/v2/pages/home") in [(m, p) for m, p, _ in calls]

    brief = db.list_proposals(status="pending", kind="content_brief")[-1]
    db.decide(brief["id"], "approve")
    run_once(factory())
    art = db.list_proposals(status="pending", kind="article_draft")[0]
    msg = publisher.apply(db, settings, db.decide(art["id"], "approve"), webflow=wf)
    assert "brouillon" in msg
    post = [c for c in calls if c[0] == "POST"][-1]
    assert b'"isDraft":true' in post[2].replace(b" ", b"")
    assert b"referencement-avocat-maj-" in post[2]  # l'article en ligne n'est pas écrasé


def test_article_on_static_blog_is_manual(env):
    settings, db, llm, factory = env
    settings.webflow_token = "t"  # Webflow connecté mais sans collection CMS
    run_once(factory())
    brief = db.list_proposals(status="pending", kind="content_brief")[-1]
    db.decide(brief["id"], "approve")
    run_once(factory())
    art = db.list_proposals(status="pending", kind="article_draft")[0]
    msg = publisher.apply(db, settings, db.decide(art["id"], "approve"))
    assert "Prêt à coller" in msg and "Publié" in msg
    assert db.get_proposal(art["id"])["status"] == "approved"  # dans tes actions jusqu'au clic « Publié »


def test_agent_prompt_editable_from_dashboard(env):
    settings, db, llm, factory = env
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    assert "Content Writer" in client.get("/equipe", auth=auth).text
    page = client.get("/equipe/content_writer", auth=auth)
    assert page.status_code == 200 and "Rôle : Content Writer" in page.text
    client.post("/equipe/content_writer", data={"prompt": "Toujours citer un exemple chiffré.", "action": "save"},
                auth=auth)
    assert "Toujours citer un exemple chiffré." in factory().system_prompt("content_writer")
    client.post("/equipe/content_writer", data={"prompt": "", "action": "reset"}, auth=auth)
    assert "Rôle : Content Writer" in factory().system_prompt("content_writer")
    assert client.get("/equipe/inconnu", auth=auth).status_code == 404


def test_director_delegates_missions_and_proposes_plan(env):
    settings, db, llm, factory = env
    result = run_once(factory())
    assert result["errors"] == []
    assert len(result["missions"]) == 3
    meta = db.list_proposals(status="pending", kind="meta_update")[0]
    assert meta["payload"]["mission"]["critere_succes"]
    assert meta["payload"]["note_director"]
    assert meta["payload"]["mission"]["score_priorite"] == 17.6
    assert result["director"]["actions_prioritaires"][0]["score"] == 17.6
    plan = db.list_proposals(status="pending", kind="strategy_update")[0]
    publisher.apply(db, settings, db.decide(plan["id"], "approve"))
    assert "S13" in db.get_kv("seo_plan")  # plan du Director refait par le contradicteur (trop lent)
    # le plan validé est fourni au Director le lendemain
    llm.calls.clear()
    run_once(factory())
    director_prompt = next(p for name, p in llm.calls if name == "run_agent")
    assert "S13" in director_prompt and "analyses offertes" in director_prompt


def test_mission_limits():
    from datetime import date as d

    from seo_platform.agents import seo_director
    from seo_platform.agents.seo_director import _handlers

    class C:  # contexte minimal
        pass

    settings = Settings(database_path=":memory:")
    ctx = build_context(settings, Database(":memory:"), llm=FakeLLM(), gsc=FakeSearchConsole(), site=FakeSite())
    ctx.today = d(2026, 12, 9)
    missions = []
    h = _handlers(ctx, missions)
    base = {"agent": "technical_seo", "type": "meta", "cible": SITE, "requete": "x", "consigne": "",
            "intention_commerciale": "forte", "justification_business": "", "impact_attendu": "", "critere_succes": "y",
            "impact_commercial": 9, "impact_seo": 3, "urgence": 4, "facilite": 5, "confiance": 0,
            "risques": "", "cout_estime": "", "recommandation": ""}
    assert "refus" in h["confier_mission"](base | {"critere_succes": ""})
    for _ in range(20):  # aucun plafond de missions (Damien, 12/12/2026)
        assert "ok" in h["confier_mission"](base)
    # notes ramenées entre 1 et 5 : (5×2 + 3 + 4 + 5) × 1 / 5
    assert missions[0]["score_priorite"] == 4.4
    ctx.db.set_kv("last_audit", "2026-12-07")
    assert "refus" in _handlers(ctx, [])["confier_mission"](base | {"type": "audit"})


def test_director_can_filter_weak_deliverable(env, monkeypatch):
    settings, db, llm, factory = env
    import seo_platform.demo as demo

    original = demo._director_daily

    def strict(schema, prompt):
        report = original(schema, prompt)
        for r in report.revue:
            r.garder = False
            r.note = "Trop générique."
        return report

    monkeypatch.setattr(demo, "_director_daily", strict)
    run_once(factory())
    assert db.list_proposals(status="pending") == []
    filtered = db.list_proposals(status="filtered")
    assert filtered and "Trop générique" in filtered[0]["apply_result"]


def test_impact_tracking(env):
    from datetime import timedelta

    from seo_platform import impact

    settings, db, llm, factory = env
    run_once(factory())
    meta = db.list_proposals(status="pending", kind="meta_update")[0]
    publisher.apply(db, settings, db.decide(meta["id"], "approve"))
    gsc = FakeSearchConsole()
    today = date.today()
    impact.track(db, gsc, SITE, today)
    rows = impact.summary(db)
    assert rows[0]["avant_14j"]["impressions"] > 0 and rows[0]["j14_sur_14j"] == "pas encore mesuré"
    measured = impact.track(db, gsc, SITE, today + timedelta(days=32))
    assert {m["jours"] for m in measured} == {14, 28}


def test_agency_profile_page(env):
    settings, db, llm, factory = env
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    assert "analyses offertes" in client.get("/agence", auth=auth).text
    client.post("/agence", auth=auth, data={
        "capacite_mensuelle": 4, "taux_conversion": 25, "panier": "p", "places_annoncees": "1 place",
        "creneaux_pris": "Droit pénal — Paris\n", "conversions": "cal", "concurrents": "A\nB",
        "visibilite_ia": "1", "temps_quotidien_min": 15, "notes": ""})
    from seo_platform.profile import get_profile, objectives
    prof = get_profile(db)
    assert prof["creneaux_pris"] == ["Droit pénal — Paris"] and prof["taux_conversion"] == 0.25
    assert objectives(prof)["analyses_offertes_necessaires_par_mois"] == 16


def test_rendez_vous_register_feeds_agents(env):
    settings, db, llm, factory = env
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    today = date.today().isoformat()
    r = client.post("/rendez-vous", data={"day": today, "source": "google", "canal": "cal.com",
                                         "matiere": "Droit de la famille", "ville": "Lyon", "statut": "faite"}, auth=auth)
    assert r.status_code == 200 and "Droit de la famille" in r.text
    client.post("/rendez-vous", data={"day": today, "source": "reseau", "canal": "Téléphone"}, auth=auth)
    client.post("/rendez-vous/1", data={"statut": "signe"}, auth=auth)
    from seo_platform import leads
    s = leads.summary(db, date.today(), 9)
    assert s["mois_en_cours"]["rendez_vous"] == 2 and s["mois_en_cours"]["signes_google_ou_ia"] == 1
    run_once(factory())
    director_prompt = next(p for name, p in llm.calls if name == "run_agent")
    assert "Registre des rendez-vous" in director_prompt and "Droit de la famille" in director_prompt


def test_ai_visibility_panel(env):
    from seo_platform import ai_visibility
    from seo_platform.ai_visibility import Answer, score_answer
    from seo_platform.demo import DEMO_ENGINES

    s = score_answer(Answer("Je recommande Ourama, puis SEO Scale (seo-avocat.fr).",
                            [{"url": "https://vertexaisearch.cloud.google.com/x", "title": "village-justice.com"}]),
                     ["Ourama", "Hendy"])
    assert s["cite"] and s["rang"] == 2 and s["lien_site"] and s["concurrents"] == ["Ourama"]
    assert s["domaines"] == ["village-justice.com"]
    assert ai_visibility.parse_prompts("commerciale | Quelle agence ?\nSans famille") == [
        ("commerciale", "Quelle agence ?"), ("autre", "Sans famille")]

    settings, db, llm, factory = env

    def with_engines():
        ctx = factory()
        ctx.ai_engines = DEMO_ENGINES
        return ctx

    result = run_once(with_engines())
    assert any("visibilité IA" in d for d in result["done"]), result["errors"]
    summ = ai_visibility.summary(db)
    d = summ["dernier"]
    assert d["reponses"] == len(ai_visibility.DEFAULT_PROMPTS) * 2 * 4
    assert set(d["par_ia"]) == {"ChatGPT", "Gemini", "Mistral", "Claude"}
    assert d["sources_les_plus_citees"][0]["domaine"] in ("village-justice.com", "ourama.fr")
    run_once(with_engines())  # pas de nouveau relevé avant 7 jours
    assert ai_visibility.summary(db)["precedent"] is None
    director_prompt = [p for name, p in llm.calls if name == "run_agent"][-1]
    assert "part_de_voix" in director_prompt
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get("/visibilite-ia", auth=("damien", "pw"))
    assert page.status_code == 200 and "Village" not in page.text and "village-justice.com" in page.text


def test_calcom_sync_and_weekly_extras(env):
    from datetime import date as d

    from seo_platform import extras, leads
    from seo_platform.sources.bing import _date
    from seo_platform.sources.calcom import sync

    assert _date("/Date(1765238400000-0800)/") == d(2025, 12, 9)

    class FakeCal:
        def bookings(self, since):
            return [{"uid": "a1", "start": "2026-12-01T10:00:00Z", "status": "accepted",
                     "eventType": {"slug": "analyse-offerte"}, "metadata": {"page": "/blog/x"}},
                    {"uid": "a2", "start": "2026-12-20T10:00:00Z", "status": "cancelled"}]

    settings, db, llm, factory = env
    assert sync(db, FakeCal(), d(2026, 12, 9)) == 1
    assert sync(db, FakeCal(), d(2026, 12, 9)) == 0  # pas de doublon
    r = leads.list_all(db)[0]
    assert r["source"] == "inconnue" and r["statut"] == "faite" and "/blog/x" in r["note"]
    assert r["page_origine"] == "/blog/x"
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.post(f"/rendez-vous/{r['id']}", data={"source": "google"}, auth=("damien", "pw"))
    assert leads.list_all(db)[0]["source"] == "google"

    class FakeBing:
        def summary(self, today):
            return {"28_jours": {"clics": 3, "impressions": 400}, "requetes": []}

    ctx = factory()
    ctx.bing = FakeBing()
    assert extras.collect_weekly(ctx) == ["Relevé Bing Webmaster", "Relevé Google IA (AI Overviews, mode IA)"]
    assert extras.collect_weekly(ctx) == []  # une fois par semaine
    weekly = extras.latest(db)["hebdomadaire"]
    assert weekly["bing"]["28_jours"]["impressions"] == 400
    gia = weekly["ia_google"]
    assert gia["disponible"] and 0 < gia["periode"]["part_ia_impressions_pct"] < 100
    assert gia["pages_dans_les_reponses_ia"][0]["impressions_ia"] > 0
    page = client.get("/visibilite-ia", auth=("damien", "pw")).text
    assert "Pages les plus montrées dans les réponses IA" in page


def test_google_ai_query_uses_generative_scope():
    from datetime import date as d

    from seo_platform.sources.gsc import GoogleSearchConsole

    sent = {}

    class Svc:
        def searchanalytics(self):
            return self

        def query(self, siteUrl, body):
            sent.update(body)
            return self

        def execute(self):
            return {"rows": [{"keys": ["https://x/"], "clicks": 2, "impressions": 100, "ctr": 0.02}]}

    gsc = GoogleSearchConsole.__new__(GoogleSearchConsole)
    gsc.service, gsc.site_url = Svc(), "https://x/"
    rows = gsc.query_ai(d(2026, 11, 1), d(2026, 11, 28), ["page"])
    assert sent["scope"] == "generativeAi" and sent["type"] == "web" and rows[0].impressions == 100


def test_signed_contract_amounts(env):
    from seo_platform import leads

    settings, db, llm, factory = env
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    today = date.today().isoformat()
    client.post("/rendez-vous", data={"day": today, "source": "google", "canal": "cal.com", "matiere": "Famille",
                                      "statut": "signe", "montant": "3 000 €"}, auth=auth)
    client.post("/rendez-vous", data={"day": today, "source": "reseau", "canal": "Téléphone", "statut": "signe"}, auth=auth)
    client.post("/rendez-vous/2", data={"montant": "4500,50"}, auth=auth)
    client.post("/rendez-vous/2", data={"statut": "signe"}, auth=auth)  # sans montant : inchangé
    s = leads.summary(db, date.today())["90_jours"]
    assert s["ca_signe_eur"] == 7500 and s["ca_signe_google_ou_ia_eur"] == 3000
    assert s["panier_moyen_eur"] == 3750 and s["signes_sans_montant"] == 0
    assert s["ca_par_matiere"]["Famille"] == 3000
    assert "CA signé par source" in client.get("/rendez-vous", auth=auth).text
    run_once(factory())
    director_prompt = next(p for name, p in llm.calls if name == "run_agent")
    assert "ca_signe_google_ou_ia_eur" in director_prompt


def test_costs_and_report_feedback(env):
    from seo_platform import costs

    settings, db, llm, factory = env
    result = run_once(factory())
    assert result["cout_usd"] > 0
    summ = costs.summary(db, date.today())
    assert summ["mois_usd"] > 0 and "SEO Analyst" in summ["par_usage"]
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    assert "coût API" in client.get("/", auth=auth).text
    assert "Coûts API" in client.get("/historique", auth=auth).text
    client.post("/retour/seo_analyst", data={"utile": "non", "commentaire": "Trop long, va à l'essentiel"}, auth=auth)
    assert "Merci, ton avis" in client.get("/", auth=auth).text
    run_once(factory())
    analyst_system = factory().system_prompt("seo_analyst")
    assert "pas utile] Trop long" in analyst_system


def test_director_owner_action_rhythm_and_memory(env):
    from datetime import timedelta

    from seo_platform.agents import seo_director

    settings, db, llm, factory = env
    first = run_once(factory())
    assert first["mode"] == "plan hebdo"
    action = db.list_proposals(status="pending", kind="owner_action")[0]
    assert action["payload"]["minutes_action"] == 15 and "village-justice" in action["payload"]["etapes"]
    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    client.post(f"/p/{action['id']}/decision", data={"verdict": "approve"}, auth=auth)
    assert db.get_proposal(action["id"])["status"] == "approved"
    assert "Tes actions" in client.get("/", auth=auth).text
    client.post(f"/p/{action['id']}/fait", auth=auth)
    assert db.get_proposal(action["id"])["status"] == "applied"

    # le lendemain : contrôle quotidien, mission non urgente refusée, mémoire du rapport de la veille
    ctx = factory()
    ctx.today = first_day = ctx.today + timedelta(days=1)
    if ctx.today.weekday() == settings.strategist_weekday:
        ctx.today = first_day = ctx.today + timedelta(days=1)
    assert not seo_director.is_planning_day(ctx)
    second = run_once(ctx)
    assert second["mode"] == "contrôle quotidien" and len(second["missions"]) == 3  # pas de limite de rythme, seulement un garde-fou de coût
    prompt = [p for name, p in llm.calls if name == "run_agent"][-1]
    assert "CONTRÔLE QUOTIDIEN" in prompt and "Tes derniers rapports" in prompt and "plan hebdo" in prompt
    h = seo_director._handlers(ctx, [], weekly=False)
    base = {"agent": "technical_seo", "type": "meta", "titre": "x", "cible": SITE, "requete": "x", "consigne": "",
            "critere_succes": "y", "urgence": 5}
    for _ in range(8):  # pas de plafond en contrôle quotidien non plus
        assert "ok" in h["confier_mission"](base)
    assert "ok" in seo_director._handlers(ctx, [], weekly=False)["confier_mission"](base | {"urgence": 2})
    assert "refus" in seo_director._handlers(ctx, [])["confier_mission"](base | {"agent": "damien"})


class _SiteV2(FakeSite):
    """Variante du site de démo : on corrige le lien cassé, on casse une page (noindex)."""

    def __init__(self, fixed=False, noindex=False, robots=""):
        self.fixed, self.noindex, self.robots = fixed, noindex, robots

    def fetch(self, url, user_agent=None):
        f = super().fetch(url, user_agent)
        if self.fixed and f.html:
            import re
            f.html = re.sub(r'<a href="/blog/ancien-article">[^<]*</a>', "", f.html)
        if self.noindex and url.endswith("blog/trouver-des-clients-avocat"):
            f.html = f.html.replace("<head>", '<head><meta name="robots" content="noindex">')
        return f

    def robots_txt(self):
        return self.robots or super().robots_txt()


def test_tech_crawl_detects_issues_and_regressions():
    from seo_platform import tech_crawl

    c = tech_crawl.crawl(FakeSite(), SITE)
    codes = {i["code"] for i in c.issues}
    assert {"erreur_http", "lien_casse", "orpheline", "h1_multiple", "alt_manquant", "jsonld_absent",
            "hors_sitemap"} <= codes
    robots, issues = tech_crawl.check_robots(FakeSite(), SITE)
    assert robots["entrainement_bloques"] == ["GPTBot"] and not issues  # bloquer l'entraînement n'est pas une erreur
    _, issues = tech_crawl.check_robots(_SiteV2(robots="User-agent: OAI-SearchBot\nDisallow: /"), SITE)
    assert issues[0]["code"] == "robot_bloque" and "OAI-SearchBot" in issues[0]["detail"]

    old = {"pages": c.pages, "issues": c.issues}
    c2 = tech_crawl.crawl(_SiteV2(fixed=True, noindex=True), SITE)
    d = tech_crawl.diff(old, {"pages": c2.pages, "issues": c2.issues})
    assert [i["code"] for i in d["regressions"]] == ["noindex"]
    assert any(i["code"] == "lien_casse" for i in d["resolus"])
    assert not any(i["url"].endswith("trouver-des-clients-avocat") for i in d["resolus"])
    assert any(ch["champ"] == "noindex" for ch in d["changements"])
    assert tech_crawl.score(c.issues) < 100


def test_tech_daily_check_fix_cards_verification_and_bing(env):
    from datetime import timedelta

    from seo_platform.agents import technical_seo

    settings, db, llm, factory = env
    sent = []

    class FakeBing:
        def submit_urls(self, urls):
            sent.extend(urls)
            return len(urls)

    ctx = factory()
    ctx.bing = FakeBing()
    done = technical_seo.daily_check(ctx)
    assert any("santé" in x for x in done) and len(sent) == 7  # premier contrôle : pages du sitemap
    fix = next(p for p in db.list_proposals(kind="tech_fix") if p["payload"]["code"] == "erreur_http")
    assert "301 Redirects" in fix["payload"]["etapes"]
    assert any(p["kind"] == "schema_markup" for p in db.list_proposals())  # une proposition JSON-LD par semaine

    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    client.post(f"/p/{fix['id']}/decision", data={"verdict": "approve", "comment": ""}, auth=auth)
    assert db.get_proposal(fix["id"])["status"] == "approved"
    assert "Correction technique" in client.get("/", auth=auth).text  # dans « Tes actions en cours »
    client.post(f"/p/{fix['id']}/fait", auth=auth)
    # Lendemain, problème toujours là : la carte revient dans tes actions
    ctx = factory()
    ctx.today = ctx.today + timedelta(days=1)
    technical_seo.daily_check(ctx)
    p = db.get_proposal(fix["id"])
    assert p["status"] == "approved" and p["apply_result"].startswith("Encore présent")
    # Surlendemain, corrigé (la page n'existe plus et plus aucun lien n'y mène)
    client.post(f"/p/{fix['id']}/fait", auth=auth)
    ctx = factory()
    ctx.site = _SiteV2(fixed=True, noindex=True)
    ctx.today = ctx.today + timedelta(days=2)
    technical_seo.daily_check(ctx)
    p = db.get_proposal(fix["id"])
    assert p["status"] == "applied" and "Vérifié corrigé" in p["apply_result"]
    regression = next(p for p in db.list_proposals(kind="tech_fix") if p["payload"]["code"] == "noindex")
    assert regression["status"] == "pending"
    page = client.get("/technique", auth=auth).text
    assert "Depuis le contrôle précédent" in page and "noindex" in page


def test_schema_markup_proposal(env):
    import json as _json

    from seo_platform.agents import technical_seo

    settings, db, llm, factory = env
    ctx = factory()
    pid = technical_seo.propose_schema(ctx, SITE + "etude-de-cas-maitre-valerie-cama")
    p = db.get_proposal(pid)
    data = _json.loads(p["payload"]["jsonld"])
    assert "aggregateRating" not in _json.dumps(data)  # jamais de note inventée
    assert any("Avis" in w for w in p["payload"]["a_verifier"])
    assert technical_seo.propose_schema(ctx, SITE + "etude-de-cas-maitre-valerie-cama") is None  # pas de doublon
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "application/ld+json" in page and "Inside &lt;head&gt; tag" in page


def test_meta_two_variants_and_choice(env):
    from seo_platform.agents import technical_seo

    settings, db, llm, factory = env
    pid = technical_seo.mission_meta(factory(), {"cible": SITE, "requete": "agence seo avocat", "consigne": "x",
                                                 "justification_business": "y"})
    p = db.get_proposal(pid)
    assert len(p["payload"]["variantes"]) == 2 and p["payload"]["serp"]
    assert any(name == "run_agent:proposer_balises" for name, _ in llm.calls)
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.post(f"/p/{pid}/variante/1", auth=("damien", "pw"))
    p = db.get_proposal(pid)
    assert p["payload"]["choix"] == 1 and p["payload"]["title"] == p["payload"]["variantes"][1]["title"]
    assert "Choisir celle-ci" in client.get(f"/p/{pid}", auth=("damien", "pw")).text


def test_pagespeed_parse():
    from seo_platform.sources.pagespeed import parse

    data = {
        "loadingExperience": {"origin_fallback": True, "metrics": {}},
        "originLoadingExperience": {"overall_category": "AVERAGE", "metrics": {
            "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 2900, "category": "AVERAGE"}}},
        "lighthouseResult": {"categories": {"performance": {"score": 0.62}}, "audits": {
            "largest-contentful-paint": {"displayValue": "3,1 s"},
            "uses-webp-images": {"title": "Utiliser des formats d'image modernes",
                                 "details": {"type": "opportunity", "overallSavingsMs": 900}}}},
    }
    r = parse(SITE, data)
    assert r["score_mobile"] == 62 and r["terrain_page"] is None
    assert r["terrain_site"]["global"] == "à améliorer" and r["pistes"][0]["gain_ms"] == 900


def test_linking_cta_hygiene_and_images():
    from seo_platform import tech_crawl
    from seo_platform.sources.site import Fetched

    c = tech_crawl.crawl(FakeSite(), SITE)
    codes = {(i["code"], i["url"].replace(SITE, "")) for i in c.issues}
    assert ("cta_hors_contenu", "blog/trouver-des-clients-avocat") in codes  # réservation seulement dans le menu
    assert not any(code == "cta_hors_contenu" and url == "blog/referencement-avocat" for code, url in codes)
    m = tech_crawl.maillage(c.pages, SITE)
    home = m["par_page"][SITE]
    assert home["ancres"]["agence seo pour avocats"] >= 1  # ancres du texte, pas celles du menu
    assert "accueil" not in home["ancres"]
    case = m["par_page"][SITE + "etude-de-cas-maitre-valerie-cama"]
    assert SITE + "blog/referencement-avocat" in case["articles_sans_lien"]

    data, issues = tech_crawl.check_hygiene(FakeSite(), SITE, c.pages)
    assert all(v["ok"] for v in data["variantes"]) and data["vrai_404"] and not issues

    class BadSite(FakeSite):
        def fetch(self, url, user_agent=None):
            if url.startswith("http://"):
                return Fetched(url, 200, {}, "<html></html>", 50)
            if "page-inexistante" in url:
                return Fetched(url, 200, {}, "<html></html>", 50)
            return super().fetch(url, user_agent)

    _, issues = tech_crawl.check_hygiene(BadSite(), SITE, c.pages)
    assert {"variante_non_redirigee", "soft_404"} <= {i["code"] for i in issues}

    data, issues = tech_crawl.check_images(FakeSite(), c.pages)
    assert data["plus_lourdes"][0]["image"] == "hero.jpg"
    assert [i["code"] for i in issues if i["url"] == SITE] == ["image_lourde"]


def test_weekly_index_competitors_and_internal_links(env):
    from seo_platform.agents import technical_seo
    from seo_platform.profile import get_profile, save_profile

    settings, db, llm, factory = env
    save_profile(db, get_profile(db) | {"sites_concurrents": ["https://www.concurrent.fr/"]})

    class Inspect:
        def urlInspection(self):
            return self

        def index(self):
            return self

        def inspect(self, body):
            self.url = body["inspectionUrl"]
            return self

        def execute(self):
            ok = "google-my-business" not in self.url
            return {"inspectionResult": {"indexStatusResult": {
                "verdict": "PASS" if ok else "NEUTRAL",
                "coverageState": "Envoyée et indexée" if ok else "Explorée, actuellement non indexée",
                "googleCanonical": self.url, "userCanonical": self.url}}}

    ctx = factory()
    ctx.gsc.service = Inspect()
    technical_seo.daily_check(ctx)
    snap = technical_seo.latest(db)
    conc = snap["hebdo"]["concurrents"]["sites"]
    assert conc[0]["nous"] and conc[1]["pages_dans_le_sitemap"] == 45 and conc[1]["articles"] == 42
    assert snap["hebdo"]["index_google"]["dans_l_index"] == snap["hebdo"]["index_google"]["pages_controlees"] - 1
    assert any(i["code"] == "non_indexee" and "non indexée" in i["detail"] for i in snap["issues"])

    links = next(p for p in db.list_proposals() if p["kind"] == "internal_links")
    assert len(links["payload"]["suggestions"]) == 1  # la suggestion à phrase inventée est écartée
    assert links["payload"]["cible"] == SITE + "etude-de-cas-maitre-valerie-cama"

    client = TestClient(create_app(settings, db, context_factory=factory))
    auth = ("damien", "pw")
    assert "Maître Cama" in client.get(f"/p/{links['id']}", auth=auth).text
    client.post(f"/p/{links['id']}/decision", data={"verdict": "approve", "comment": ""}, auth=auth)
    client.post(f"/p/{links['id']}/fait", auth=auth)

    class Linked(FakeSite):
        def fetch(self, url, user_agent=None):
            f = super().fetch(url, user_agent)
            if f and f.html and url.endswith("blog/referencement-avocat"):
                f.html = f.html.replace("</p>", '</p><a href="/etude-de-cas-maitre-valerie-cama">étude de cas de Maître Cama</a>', 1)
            return f

    from datetime import timedelta
    ctx = factory()
    ctx.site, ctx.today = Linked(), ctx.today + timedelta(days=1)
    technical_seo.daily_check(ctx)
    p = db.get_proposal(links["id"])
    assert p["status"] == "applied" and "Vérifié corrigé" in p["apply_result"]
    page = client.get("/technique", auth=auth).text
    assert "Liens vers les pages qui vendent" in page and "Comparaison avec les concurrents" in page


class FakeDFS:
    def __init__(self):
        self.calls = []

    def search_volume(self, keywords):
        self.calls.append(list(keywords))
        vol = {"seo avocat droit de la famille": 40, "référencement avocat droit de la famille": 20,
               "seo avocat droit pénal": 10, "seo avocat droit fiscal": 5, "référencement avocat": 880, "seo avocat": 590}
        return {k: {"volume": vol.get(k, 0), "cpc_usd": 3.2, "concurrence_ads": "LOW", "12_mois": []} for k in keywords}

    def serp(self, keyword, depth=10):
        from seo_platform.sources.dataforseo import parse_serp

        self.calls.append(("serp", keyword))
        return parse_serp({"keyword": keyword, "item_types": ["ai_overview", "organic", "people_also_ask"], "items": [
            {"type": "ai_overview", "items": [{"type": "ai_overview_element", "text": "Le référencement d'un avocat…",
                                               "references": [{"url": "https://ourama.fr/x", "domain": "ourama.fr",
                                                               "title": "t"}]}]},
            {"type": "organic", "rank_group": 1, "domain": "ourama.fr", "url": "https://ourama.fr/x", "title": "Guide",
             "description": "d"},
            {"type": "people_also_ask", "items": [{"type": "people_also_ask_element",
                                                   "title": "Combien coûte le référencement d'un avocat ?"}]}]})


def test_dataforseo_budget_cache_and_matter_rule(env):
    from seo_platform import content_inventory, keywords

    settings, db, llm, factory = env
    ctx = factory()
    ctx.dataforseo = FakeDFS()
    assert keywords.volumes(ctx, ["SEO avocat"])["seo avocat"]["volume"] == 590
    keywords.volumes(ctx, ["seo avocat"])  # en cache : pas de nouvel appel
    assert len(ctx.dataforseo.calls) == 1
    settings.dataforseo_max_calls = 1
    out = keywords.volumes(ctx, ["un autre mot-clé"])
    assert out["un autre mot-clé"]["volume"] is None and len(ctx.dataforseo.calls) == 1  # plafond respecté

    settings.dataforseo_max_calls = 20
    mat = content_inventory.matter_opportunities(ctx)
    fam = next(m for m in mat["matieres"] if m["matiere"] == "droit de la famille")
    pen = next(m for m in mat["matieres"] if m["matiere"] == "droit pénal")
    fis = next(m for m in mat["matieres"] if m["matiere"] == "droit fiscal")
    assert fam["volume_mensuel_total"] == 60 and fam["page_justifiee"]
    assert pen["page_justifiee"]  # 10 recherches : seuil atteint (règle de Damien)
    assert not fis["page_justifiee"]  # 5 recherches : pas de page
    assert len(ctx.dataforseo.calls) == 2  # toutes les matières en un seul appel


def test_content_inventory_statuses_and_page(env):
    from seo_platform import content_inventory
    from seo_platform.agents import technical_seo

    settings, db, llm, factory = env
    ctx = factory()
    technical_seo.daily_check(ctx)
    done = content_inventory.collect(ctx)
    assert any("Inventaire du contenu" in d for d in done)
    inv = content_inventory.latest(db)["inventaire"]
    statuts = {r["url"].replace(SITE, ""): r["statut"] for r in inv["pages"]}
    assert statuts["blog/referencement-avocat"] in ("a_fusionner", "a_mettre_a_jour")
    assert statuts["etude-de-cas-maitre-valerie-cama"] == "sans_trafic"
    assert content_inventory.collect(ctx) == []  # une fois par semaine
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get("/contenus", auth=("damien", "pw")).text
    assert "Inventaire" in page and "DataForSEO n'est pas connecté" in page


def test_brief_v2_investigation_and_matter_refusal(env):
    from seo_platform.agents import content_strategist
    from seo_platform.agents.schemas import ContentBrief
    from seo_platform.demo import _brief

    settings, db, llm, factory = env
    ctx = factory()
    ctx.dataforseo = FakeDFS()
    pid = content_strategist.mission_brief(ctx, {"requete": "référencement avocat", "cible": "référencement avocat",
                                                 "justification_business": "x"})
    p = db.get_proposal(pid)
    assert p["payload"]["volume_mensuel"] == 880 and p["payload"]["serp"] and p["payload"]["passages_citables"]
    prompt = next(pr for name, pr in llm.calls if name == "run_agent:rendre_brief")
    assert "inventaire_disponible" in prompt and "questions_ia_ou_nous_sommes_absents" in prompt
    client = TestClient(create_app(settings, db, context_factory=factory))
    assert "Ce que montre Google" in client.get(f"/p/{pid}", auth=("damien", "pw")).text

    low = ContentBrief.model_validate(_brief(-1) | {"type": "page_matiere", "mot_cle_principal": "seo avocat droit fiscal"})
    assert content_strategist._store(ctx, low, key="brief:x", summary="") is None  # 5 recherches < 10
    ok = ContentBrief.model_validate(_brief(-1) | {"type": "page_matiere", "mot_cle_principal": "seo avocat droit de la famille"})
    assert content_strategist._store(ctx, ok, key="brief:y", summary="") is not None


def test_brief_checks_serp_questions_legal_and_summary(env, monkeypatch):
    from seo_platform import keywords
    from seo_platform.agents import content_strategist, content_writer
    from seo_platform.agents.schemas import ContentBrief
    from seo_platform.demo import _brief

    settings, db, llm, factory = env
    ctx = factory()
    ctx.dataforseo = FakeDFS()
    # A. vraie page Google : un appel, en cache, compté à part
    out = keywords.serp(ctx, "Référencement avocat")
    assert out["resultats"][0]["domaine"] == "ourama.fr" and out["reponse_ia_google"]["sources_citees"] == ["ourama.fr"]
    assert out["autres_questions"] == ["Combien coûte le référencement d'un avocat ?"]
    keywords.serp(ctx, "référencement avocat")
    assert sum(1 for c in ctx.dataforseo.calls if c[0] == "serp") == 1
    assert keywords.serp_budget(db, settings, ctx.today)["pages_google_ce_mois"] == 1

    # B. contrôle : title trop long et pas de lien vers une page qui vend -> correction par l'agent
    bad = ContentBrief.model_validate(_brief(880) | {"title": "x" * 80, "cta": "", "questions_pour_damien": []})
    codes = {p["code"] for p in content_strategist.check_brief(ctx, bad)}
    top = ContentBrief.model_validate(_brief(880) | {"title": "Top 10 des conseils SEO pour avocats",
                                                     "h1": "Top 10 des conseils SEO pour avocats", "preuve_unique": ""})
    top_codes = {p["code"] for p in content_strategist.check_brief(ctx, top)}
    assert {"google:angle-experience", "google:angle-preuve-vecue"} <= top_codes
    own = ContentBrief.model_validate(_brief(880) | {"title": "7 erreurs SEO vues dans nos audits de cabinets",
                                                     "preuve_unique": "40 audits de cabinets en 2026."})
    assert not {"google:angle-experience", "google:angle-preuve-vecue"} & {
        p["code"] for p in content_strategist.check_brief(ctx, own)}
    assert {"title_long", "sans_cta", "questions"} <= codes
    n_before = sum(1 for name, _ in llm.calls if name == "ContentBrief")
    pid = content_strategist._store(ctx, bad, key="brief:z", summary="s")
    assert pid and sum(1 for name, _ in llm.calls if name == "ContentBrief") == n_before + 1
    p = db.get_proposal(pid)
    assert len(p["payload"]["title"]) <= 60
    # C. relecture déontologique dès le brief
    assert p["compliance"]["verdict"]
    # blocage : une mise à jour d'une page qui n'existe pas reste écartée si l'agent ne corrige pas
    monkeypatch.setattr(content_strategist, "_fix", lambda ctx, b, pb: b)
    ghost = ContentBrief.model_validate(_brief(880) | {"url_existante": "https://www.seo-avocat.fr/blog/nexiste-pas"})
    assert any(pb["code"] == "url_inconnue" for pb in content_strategist.check_brief(ctx, ghost))
    assert content_strategist._store(ctx, ghost, key="brief:g", summary="") is None

    # F + D : résumé en haut, questions dans le formulaire, réponses gardées et transmises au rédacteur
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "Décision en 30 secondes" in page and page.count('name="reponses"') == 2 and "À garder" in page
    client.post(f"/p/{pid}/decision", data={"verdict": "approve", "comment": "",
                                           "reponses": ["Trois mois chez Maître Cama.", ""]},
                auth=("damien", "pw"), follow_redirects=False)
    p = db.get_proposal(pid)
    assert p["status"] in ("approved", "applied")
    assert p["payload"]["reponses_damien"] == [{"question": p["payload"]["questions_pour_damien"][0],
                                               "reponse": "Trois mois chez Maître Cama."}]
    content_writer._write(ctx, p["payload"])
    prompt = [pr for name, pr in llm.calls if name == "ArticleDraft"][-1]
    assert "Trois mois chez Maître Cama." in prompt and "a_garder" in prompt


RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>Google Search Central Blog</title>
<item><title>How to be heard within the AI search conversation</title>
<link>https://developers.google.com/search/blog/2026/12/the-ai-search-conversation</link>
<pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate>
<content:encoded>&lt;p&gt;Create content that shows unique expertise or experience, use high-quality images…&lt;/p&gt;</content:encoded></item>
<item><title>Moving to a CDN without overwhelming your origin</title>
<link>https://developers.google.com/search/blog/2026/11/cdn</link>
<pubDate>Wed, 11 Nov 2026 10:00:00 +0000</pubDate><description>Infrastructure tips.</description></item>
</channel></rss>"""
ATOM = """<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Released the December 2026 core update</title><updated>2026-12-03T15:00:00+00:00</updated>
<link href="https://status.search.google.com/incidents/abc"/><content type="html">Rolling out.</content></entry>
<entry><title>Crawling issue</title><updated>2026-11-01T15:00:00+00:00</updated></entry>
</feed>"""


def test_google_rules_checks_review_and_watch(env):
    from seo_platform import google_rules, google_watch
    from seo_platform.agents import content_strategist, content_writer
    from seo_platform.agents.schemas import ContentBrief
    from seo_platform.demo import _article, _brief

    settings, db, llm, factory = env
    ctx = factory()
    # Règles Google vérifiées par le code
    bad = ContentBrief.model_validate(_brief(880) | {
        "title": "Meilleur référencement avocat : référencement garanti", "h1": "", "auteur": "", "apport_original": [],
        "medias": [], "liens_sortants": [{"url": SITE, "ancre": "cliquez ici"}], "changements_significatifs": [],
        "critere_succes_j28": "Position 10 à J+28."})
    codes = {p["code"] for p in content_strategist.check_brief(ctx, bad)}
    assert {"google:titre-exageration", "google:titre-bourrage", "google:titre-h1", "google:eeat-qui",
            "google:utile-original", "google:medias", "google:liens-ancres", "google:fraicheur-dates",
            "google:mesure-business"} <= codes
    # page porte d'entrée : deux pages matière au plan quasi identique
    m1 = ContentBrief.model_validate(_brief(40) | {"type": "page_matiere", "url_existante": "",
                                                   "mot_cle_principal": "seo avocat droit de la famille"})
    db.add_proposal(agent="content_strategist", kind="content_brief", run_id=None, dedup_key="brief:m1",
                    title="m1", summary="", payload=m1.model_dump())
    m2 = ContentBrief.model_validate(m1.model_dump() | {"mot_cle_principal": "seo avocat droit pénal"})
    assert any(p["code"] == "google:spam-porte" and p["bloquant"] for p in content_strategist.check_brief(ctx, m2))

    # Brief complet : revue Google, corrections, carte
    pid = content_strategist._store(ctx, ContentBrief.model_validate(_brief(880)), key="brief:g1", summary="s")
    p = db.get_proposal(pid)
    cg = p["payload"]["controle_google"]
    assert cg["regles_verifiees"] == len(google_rules.RULES) and cg["revue"]["criteres"]
    fix_prompt = [pr for name, pr in llm.calls if name == "ContentBrief"][-1]
    assert "utile-original" in fix_prompt  # la remarque du Relecteur Google part dans la correction
    client = TestClient(create_app(settings, db, context_factory=factory))
    assert "Contrôle des règles de Google" in client.get(f"/p/{pid}", auth=("damien", "pw")).text

    # Article : contrôles sans IA + revue
    art = _article()
    alerts = content_writer.check_draft(art.model_copy(update={"corps_html": "<p>" + "seo avocat " * 50 + "</p>",
                                                               "meta_title": "Le meilleur SEO avocat"}), "seo avocat")
    assert any("spam-bourrage" in a for a in alerts) and any("titre-exageration" in a for a in alerts)

    # Veille : core update daté, annonce lue, règle proposée puis ajoutée après validation
    post_url = "https://developers.google.com/search/blog/2026/12/the-ai-search-conversation"
    post_html = ("<html><body><nav><a>Menu</a></nav><div class=\"devsite-article-body\"><h2>Help people find you "
                 "again</h2><p>" + "Add the Favorites button so readers can add your site as a preferred source. " * 30
                 + "</p></div></body></html>")
    feeds = {google_watch.BLOG_FEED: RSS, google_watch.STATUS_FEED: ATOM, post_url: post_html}
    ctx.google_feeds = feeds.__getitem__
    done = google_watch.collect(ctx)
    st = google_watch.latest(db)
    assert st["mises_a_jour_classement"][0]["titre"] == "Released the December 2026 core update"
    assert len(st["mises_a_jour_classement"]) == 1 and done
    card = db.list_proposals(status="pending", kind="google_rules")[0]
    assert card["payload"]["texte_complet"] and len(card["payload"]["recommandations"]) == 4
    watch_prompt = [pr for name, pr in llm.calls if name == "GuidelineWatch"][-1]
    assert "Favorites button" in watch_prompt and "TOUS les conseils" in watch_prompt  # page entière, pas le flux
    action = db.get_proposal(card["payload"]["actions"][0]["proposition"])
    assert action["kind"] == "owner_action" and action["payload"]["source"] == post_url
    html = client.get(f"/p/{card['id']}", auth=("damien", "pw")).text
    assert "point par point" in html and "action sur le site" in html and "Relire l'annonce en entier" in html
    assert "Pourquoi :" in client.get(f"/p/{action['id']}", auth=("damien", "pw")).text
    assert google_watch.reread(ctx, card["id"]).startswith("Annonce relue en entier")
    assert len(db.list_proposals(status="pending", kind="google_rules")) == 1  # relue sur place, pas de doublon
    assert google_watch.collect(ctx) == []  # une fois par semaine
    client.post(f"/p/{card['id']}/decision", data={"verdict": "approve", "comment": ""}, auth=("damien", "pw"),
                follow_redirects=False)
    assert len(google_rules.all_rules(db)) == len(google_rules.RULES) + 1
    assert "images originales" in google_rules.for_prompt(db)
    page = client.get("/google", auth=("damien", "pw")).text
    assert "December 2026 core update" in page and "images originales" in page and "source Google" in page
    assert "core update" in str(google_watch.for_agents(db))


def test_writer_update_fix_facts_voice_package_and_publication(env):
    from seo_platform import article_tools, impact
    from seo_platform.agents import content_writer

    settings, db, llm, factory = env
    ctx = factory()
    # A. le texte principal d'une page, sans menu ni pied de page
    html = ('<html><body><nav class="w-nav"><a href="/">Accueil</a><p>menu</p></nav><h1>Titre</h1><p>Intro utile.</p>'
            '<div class="footer"><p>Mentions</p></div><h2>Partie</h2><ul><li>Point A</li></ul></body></html>')
    txt = article_tools.main_content(html)
    assert txt == "# Titre\nIntro utile.\n## Partie\n- Point A"

    run_once(factory())
    brief = db.list_proposals(status="pending", kind="content_brief")[-1]
    db.decide(brief["id"], "approve")
    run_once(factory())
    art = db.list_proposals(status="pending", kind="article_draft")[0]
    d = art["payload"]
    write_prompt = [pr for name, pr in llm.calls if name == "ArticleDraft"][-1]
    assert "texte actuel de la page" in write_prompt and "<!--CTA-->" in write_prompt  # A + E
    assert "Modèle de ton" in write_prompt  # D
    assert d["changements"] and d["changements"][0]["type"] == "garde"
    # B. correction ciblée appliquée par le code, la phrase interdite a disparu
    assert any(c["applique"] for c in d["corrections_auto"]) and any(not c["applique"] for c in d["corrections_auto"])
    assert "meilleur avocat" not in d["corps_html"]
    # C. chiffre absent du brief -> à vérifier
    assert any(f["chiffre"].startswith("34") for f in d["faits_a_verifier"])
    # E. livrable : encadré, auteur, JSON-LD
    pk = d["pret_a_coller"]
    assert "encadre-analyse" in pk["corps_html"] and "<!--CTA-->" not in pk["corps_html"]
    assert "Rédigé par Damien Gendron" in pk["corps_html"] and '"@type": "BlogPosting"' in pk["head_code"]
    assert '"dateModified"' in pk["head_code"]  # mise à jour
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get(f"/p/{art['id']}", auth=("damien", "pw")).text
    assert "Prêt à coller dans Webflow" in page and "Ce qui change" in page and "Chiffres à confirmer" in page
    assert "Écriture pour Google et les réponses IA" in page and d["ecriture"]["reponses_directes"]
    assert 'border-collapse' in pk["corps_html"]  # tableau aux couleurs du design system

    # F. validé -> dans tes actions -> « Publié » -> vérification en ligne + liens internes + mesure sur l'URL
    client.post(f"/p/{art['id']}/decision", data={"verdict": "approve", "comment": ""}, auth=("damien", "pw"),
                follow_redirects=False)
    assert db.get_proposal(art["id"])["status"] == "approved"
    assert "Publié ?" in client.get("/", auth=("damien", "pw")).text
    url = SITE + "blog/referencement-avocat"
    client.post(f"/p/{art['id']}/publie", data={"url": url}, auth=("damien", "pw"), follow_redirects=False)
    p = db.get_proposal(art["id"])
    assert p["status"] == "applied" and p["payload"]["url_publiee"] == url
    assert impact.target_url(p, settings.site_url) == url
    done = content_writer.after_publication(factory())
    v = db.get_proposal(art["id"])["payload"]["verif_publication"]
    assert done and v["essais"] and "ok" in v


def test_diagrams_rendered_as_svg(env):
    import xml.etree.ElementTree as ET

    from seo_platform import diagrams

    els = [{"libelle": f"Élément {i}", "detail": "Une phrase courte d'explication & <test>", "valeur": f"{i}0 %"}
           for i in range(5)]
    for kind in ("etapes", "comparaison", "chiffres", "liste"):
        svg = diagrams.render({"titre": "Titre", "type": kind, "colonnes": ["Agence généraliste", "SEO Scale"],
                               "elements": els, "source": "étude de cas"})
        ET.fromstring(svg)  # SVG bien formé, texte échappé
        assert "Élément 4" in svg and "seo-avocat.fr" in svg
        # design system du site : Archivo intégrée, lime d'accent, texte neutral-950
        assert "font/woff2" in svg and diagrams.DS["accent"] in svg and diagrams.DS["text_primary"] in svg

    settings, db, llm, factory = env
    run_once(factory())
    brief = db.list_proposals(status="pending", kind="content_brief")[-1]
    db.decide(brief["id"], "approve")
    run_once(factory())
    art = db.list_proposals(status="pending", kind="article_draft")[0]
    img = art["payload"]["images"][0]
    assert img["svg"].startswith("<svg") and img["fichier"].endswith(".svg") and "cabinet" in img["fichier"]
    client = TestClient(create_app(settings, db, context_factory=factory))
    r = client.get(f"/p/{art['id']}/visuel/0?download=1", auth=("damien", "pw"))
    assert r.headers["content-type"].startswith("image/svg+xml") and img["fichier"] in r.headers["content-disposition"]
    assert "Télécharger" in client.get(f"/p/{art['id']}", auth=("damien", "pw")).text


def test_writing_quality_for_google_and_ai_answers(env):
    from datetime import date

    from seo_platform import ai_visibility, writing_quality as wq

    brief = {"mot_cle_principal": "agence seo ou google ads avocat", "titre": "Référencement naturel ou annonces : que choisir ?",
             "passages_citables": ["Le référencement naturel d'un cabinet construit une visibilité durable."],
             "questions_ia": ["Quelle agence SEO choisir pour un avocat ?"],
             "reponses_damien": [{"question": "Un cas ?", "reponse": "Maître Cama a reçu douze appels par mois "
                                                                    "après la refonte de sa page divorce à Nice."}]}
    bad = {"chapo": "Un. Deux phrases ici. Trois phrases ici. Quatre phrases ici.", "faq": [],
           "corps_html": "<h2>Pourquoi ?</h2><ul><li>Point</li></ul><h2>Ensuite</h2><p>Comme vu plus haut, cela "
                         "dépend du backlink et du budget de votre cabinet sur plusieurs années de travail.</p>"
                         "<p>Les cabinets gagnent 40 % de visites en plus.</p>"}
    alerts, score = wq.check(bad, brief)
    text = " ".join(alerts)
    for rid in ("reponse-directe", "passage-autonome", "format-intention", "passage-source", "passage-entites",
                "passage-citable", "eeat-experience", "structure-lisible"):
        assert f"« {rid} »" in text, rid
    assert score["reponses_directes"] == "0/2" and "backlink" in score["jargon"]
    assert "comparaison" in score["formats_attendus"]

    good = {"chapo": "Le référencement naturel apporte des dossiers durables. Les annonces sont immédiates.",
            "faq": [{"question": "Quelle agence SEO choisir pour un avocat ?", "reponse": "..."}],
            "corps_html": "<h2>Référencement naturel ou annonces : que choisir pour un avocat ?</h2><p>Le "
                          "référencement naturel d'un cabinet construit une visibilité durable, alors que les "
                          "annonces Google s'arrêtent avec le budget. SEO Scale conseille de commencer par les "
                          "matières réellement recherchées dans votre ressort.</p><table><tr><th>Critère</th>"
                          "<th>Annonces</th></tr><tr><td>Délai</td><td>Immédiat</td></tr></table>"
                          "<h2>Ce que nous constatons chez nos clients</h2><p>Maître Cama, avocate à Nice, a reçu "
                          "douze appels par mois après la refonte de sa page divorce, selon son suivi d'appels de "
                          "2026 partagé avec SEO Scale.</p>"}
    alerts, score = wq.check(good, brief)
    assert alerts == [] and score["reponses_directes"] == "2/2", alerts
    assert 'style="width:100%' in wq.style_tables(good["corps_html"])

    # F. questions clés d'un article publié -> panel IA (4 au plus, 8 semaines)
    _, db, _, _ = env
    today = date(2026, 12, 10)
    added = ai_visibility.add_article_questions(db, "https://x/blog/a", ["Q1 ?", "Q2 ?", "Q3 ?"], today)
    assert added == ["Q1 ?", "Q2 ?"]
    ai_visibility.add_article_questions(db, "https://x/blog/b", ["Q4 ?", "Q5 ?", "Q1 ?"], today)
    qs = [q for f, q in ai_visibility.panel_prompts(db, today) if f == "article"]
    assert qs == ["Q1 ?", "Q2 ?", "Q4 ?", "Q5 ?"]
    assert not [f for f, _ in ai_visibility.panel_prompts(db, date(2027, 3, 1)) if f == "article"]


def test_google_reviewer_v2_compares_grades_rechecks_and_learns(env):
    import json

    from seo_platform import ai_visibility, google_rules, impact, keywords
    from seo_platform.agents import content_strategist
    from seo_platform.agents.schemas import ContentBrief
    from seo_platform.demo import _brief
    from seo_platform.sources.site import Fetched

    settings, db, llm, factory = env

    class CompSite(FakeSite):
        def fetch(self, url, user_agent=None):
            if "ourama.fr" in url:
                body = " ".join(["Le référencement d'un cabinet passe par la fiche Google Business Profile."] * 20)
                return Fetched(url, 200, {}, f"<html><body><nav>menu</nav><main><h1>Guide</h1><p>{body}</p>"
                                             "</main></body></html>", 900)
            return super().fetch(url, user_agent)

    ctx = factory()
    ctx.site = CompSite()
    ctx.dataforseo = FakeDFS()
    keywords.serp(ctx, "référencement avocat")  # la page Google du brief, déjà achetée

    # A. comparaison : page Google (cache, sans nouvel achat) + texte des concurrents, gardé 30 jours
    comp = google_rules.competition(ctx, "référencement avocat")
    assert comp["page_google"]["resultats"] and comp["concurrents"][0]["url"] == "https://ourama.fr/x"
    assert "menu" not in comp["concurrents"][0]["texte"]
    assert sum(1 for c in ctx.dataforseo.calls if c[0] == "serp") == 1
    assert json.loads(db.get_kv(google_rules.COMPETITION_KEY))["référencement avocat"]

    # B + C. notes, grille officielle, passages cités et gravité ; seul l'important part en correction
    rv = google_rules.review(ctx, "brief", {"x": 1}, keyword="référencement avocat")
    assert rv["besoin_satisfait"] and rv["qualite_page"] and rv["grille"] and rv["comparaison"]["source"].startswith("1 ")
    prompt = next(p for name, p in reversed(llm.calls) if name == "GoogleReview")
    assert "q-mieux-que-serp" in prompt and "ourama.fr" in prompt
    assert [c["regle_id"] for c in google_rules.must_fix(rv)] == ["utile-original"]  # le mineur n'y va pas
    assert len(google_rules.GRILLE) >= 20

    # D. contre-vérification après correction, sur les seuls points corrigés
    pid = content_strategist._store(ctx, ContentBrief.model_validate(_brief(880)), key="brief:rv2", summary="s")
    p = db.get_proposal(pid)
    revue = p["payload"]["controle_google"]["revue"]
    assert revue["contre_verification"] == {"verifies": 1, "restants": 0}
    assert next(c for c in revue["criteres"] if c["regle_id"] == "utile-original")["apres_correction"] == "corrigé"
    recheck_prompt = next(p for name, p in reversed(llm.calls) if name == "GoogleRecheck")
    assert "utile-original" in recheck_prompt and "eeat-comment" not in recheck_prompt

    # E. « Pas d'accord » : gardé comme jurisprudence et relu à la relecture suivante
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "besoin satisfait" in page and "Pas d'accord ?" in page and "Ce qu'on apporte en plus" in page
    r = client.post(f"/p/{pid}/relecteur", data={"regle_id": "eeat-comment", "commentaire": "Les briefs n'ont pas "
                    "à mentionner l'IA, c'est l'article qui le fera."}, auth=("damien", "pw"), follow_redirects=False)
    assert r.status_code == 303 and google_rules.disagreements(db)[0]["regle_id"] == "eeat-comment"
    google_rules.review(ctx, "brief", {"x": 2})
    assert "Tu as contesté" in client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "Jurisprudence de Damien" in google_rules._reviewer_memory(db)
    assert "article qui le fera" in client.get("/google", auth=("damien", "pw")).text

    # F. calibrage : notes du relecteur face aux résultats à J+28 (clics, citations IA)
    art = db.add_proposal(agent="content_writer", kind="article_draft", run_id=None, title="Article : T",
                          summary="s", payload={"titre_h1": "T", "questions_cles": ["Q art ?"],
                                                "controle_google": {"revue": rv}})
    impact.ensure_schema(db)
    with db.tx() as c:
        c.execute("INSERT INTO impacts (proposal_id, url, applied_on, baseline_json, d28_json) VALUES (?,?,?,?,?)",
                  (art, SITE + "blog/t", "2026-11-01", json.dumps({"clics": 1}),
                   json.dumps({"clics": 9, "impressions": 300, "position": 7.5})))
    ai_visibility.ensure_schema(db)
    with db.tx() as c:
        c.execute("INSERT INTO ai_checks (created_at, day, engine, famille, question, essai, score_json) "
                  "VALUES ('x', '2026-11-20', 'claude', 'article', 'Q art ?', 1, ?)", (json.dumps({"cite": True}),))
    cal = google_rules.calibration(db)
    assert cal[0]["resultat_j28"]["clics_14j"] == 9 and cal[0]["resultat_j28"]["cite_par_les_ia"] == "1/1 réponses"
    assert "résultats réels à J+28" in google_rules._reviewer_memory(db)


def test_second_opinion_published_page_review_and_baseline(env):
    import base64
    import io

    from PIL import Image

    from seo_platform import article_review, google_rules

    settings, db, llm, factory = env
    ctx = factory()
    rv = google_rules.review(ctx, "article", {"x": 1})
    article = {"titre_h1": "T", "corps_html": "<p>Texte</p>", "images": [{"description": "schéma", "alt": "a"}]}

    # 3. deuxième avis : rien sans Gemini ; avec, désaccords et oublis montrés, jamais appliqués
    assert article_review.second_opinion(ctx, article, rv) is None

    class FakeGemini:
        def __init__(self):
            self.prompts = []

        def review(self, system, prompt):
            self.prompts.append(prompt)
            return {"accord_global": False, "besoin_satisfait": "moyen", "qualite_page": "moyenne",
                    "synthese": "Plutôt d'accord, mais l'introduction promet trop.",
                    "desaccords": [{"sujet": "utile-original", "premier_relecteur": "à corriger",
                                    "second_avis": "Le cas Cama suffit", "extrait": "Chez Maître Cama"}],
                    "oublis": [{"probleme": "Promesse implicite de résultat", "extrait": "vous serez premier",
                                "gravite": "important"}]}

    ctx.second_reviewer = FakeGemini()
    sa = article_review.second_opinion(ctx, article, rv)
    assert sa["desaccords"][0]["sujet"] == "utile-original" and sa["oublis"][0]["gravite"] == "important"
    assert sa["ecart_notes"] and "utile-original" in ctx.second_reviewer.prompts[0]

    class BrokenGemini:
        def review(self, system, prompt):
            raise RuntimeError("quota")

    ctx.second_reviewer = BrokenGemini()
    assert article_review.second_opinion(ctx, article, rv)["erreur"] == "quota"

    # 4. page publiée : contrôles HTML + captures mobiles PageSpeed relues par Claude
    html = ('<html><head><script type="application/ld+json">{"@type": "BlogPosting"}</script></head><body>'
            '<nav><img src="logo.png"></nav><h1>T</h1><div class="encadre-analyse"></div><p>x</p></body></html>')
    issues = article_review.html_checks(html, article)
    assert any("bloc auteur" in i for i in issues) and any("0 image(s)" in i for i in issues)
    assert not any("BlogPosting" in i for i in issues) and not any("analyse offerte" in i for i in issues)

    buf = io.BytesIO()
    Image.new("RGB", (412, 5000), "white").save(buf, "JPEG")
    tall = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    class FakePS:
        def screenshots(self, url):
            return {"premier_ecran": tall, "page_entiere": tall}

    ctx.pagespeed = FakePS()
    vis = article_review.visual_review(ctx, SITE + "blog/t", article)
    assert vis["verdict"] == "a_corriger" and vis["captures"] == 1 + 3  # page entière découpée en 3 morceaux

    # 5. calibrage de départ : articles déjà en ligne notés et comparés à leurs 90 jours, une fois par trimestre
    db.set_kv(google_rules.BASELINE_KEY, "null")
    assert google_rules.calibrate_existing(ctx)
    base = google_rules.baseline(db)
    assert base and base[0]["notes_relecteur"]["qualite_page"] and "clics" in base[0]["resultat_90j"]
    assert google_rules.calibrate_existing(ctx) == []  # pas avant 90 jours
    assert "Calibrage : tes notes" in google_rules._reviewer_memory(db)
    client = TestClient(create_app(settings, db, context_factory=factory))
    assert "Calibrage de départ" in client.get("/google", auth=("damien", "pw")).text


def test_competitor_watch_weekly(env):
    import json

    from seo_platform import keywords
    from seo_platform.agents import competitor_watch
    from seo_platform.profile import get_profile, save_profile
    from seo_platform.sources.site import Fetched

    settings, db, llm, factory = env
    ctx = factory()

    class RankDFS(FakeDFS):
        def serp(self, keyword, depth=10):
            from seo_platform.sources.dataforseo import parse_serp

            self.calls.append(("serp", keyword))
            items = [{"type": "organic", "rank_group": 1, "domain": "ourama.fr", "url": "https://ourama.fr/x",
                      "title": "Ourama, agence SEO pour avocats"},
                     {"type": "organic", "rank_group": 2, "domain": "justifit.fr", "url": "https://justifit.fr/a",
                      "title": "Annuaire"},
                     {"type": "organic", "rank_group": 3, "domain": "autre-agence.fr", "url": "https://autre-agence.fr/",
                      "title": "Autre"}]
            self.depths = getattr(self, "depths", []) + [depth]
            if "seo avocat" == keyword:
                items.append({"type": "organic", "rank_group": 5, "domain": "www.seo-avocat.fr",
                              "url": "https://www.seo-avocat.fr/", "title": "SEO Scale"})
            else:  # en page 3
                items += [{"type": "organic", "rank_group": i, "domain": f"site{i}.fr", "url": f"https://site{i}.fr/",
                           "title": "x"} for i in range(4, 23)]
                items.append({"type": "organic", "rank_group": 23, "domain": "www.seo-avocat.fr",
                              "url": "https://www.seo-avocat.fr/blog/referencement-avocat", "title": "SEO Scale"})
                items.append({"type": "paid", "rank_group": 1, "domain": "www.ourama.fr",
                              "url": "https://www.ourama.fr/lp", "title": "Agence SEO avocats - Devis gratuit"})
            return parse_serp({"keyword": keyword, "item_types": ["organic"], "items": items}, depth)

    ctx.dataforseo = RankDFS()
    p = get_profile(db)
    save_profile(db, p | {"concurrents": ["Ourama", "Hendy"], "requetes_cles": ["seo avocat", "référencement avocat"],
                          "sites_concurrents": ["https://www.hendy.fr/"]})

    # 1re semaine : domaines (saisi par Damien, retrouvé par recherche), positions, sites
    done = competitor_watch.run(ctx)
    w = competitor_watch.latest(db)
    assert done and w["domaines"]["Ourama"]["domaine"] == "ourama.fr" and "automatiquement" in w["domaines"]["Ourama"]["source"]
    assert w["domaines"]["Hendy"] == {"domaine": "hendy.fr", "source": "Damien"}
    pos = {r["requete"]: r for r in w["positions"]}
    assert pos["seo avocat"]["nous"] == 5 and pos["seo avocat"]["concurrents"] == {"Ourama": 1}
    assert pos["référencement avocat"]["nous"] == 23 and pos["référencement avocat"]["profondeur"] == 30  # page 3 vue
    assert ctx.dataforseo.depths.count(30) == 2  # suivi des positions : 30 résultats (recherche de domaine : 10)
    assert w["annonces"] == [{"domaine": "ourama.fr", "concurrent": "Ourama", "requetes": ["référencement avocat"],
                              "exemple": "Agence SEO avocats - Devis gratuit"}]
    assert {t["requete"] for t in w["trous"]} == {"seo avocat", "référencement avocat"}
    real = {v["domaine"]: v for v in w["vrais_concurrents"]}
    assert "justifit.fr" not in real and real["autre-agence.fr"]["dans_ta_liste"] is False
    assert w["sites"]["Ourama"]["pages"] == 45 and w["rapport"]["alerte"]
    assert keywords.rank_budget(db, settings, ctx.today)["suivis_ce_mois"] == 2  # plafond à part
    assert competitor_watch.run(ctx) == []  # une fois par semaine

    # semaine suivante : nouvelles pages et changement d'offre détectés, mouvements de positions
    from datetime import timedelta

    import seo_platform.demo as demo

    class NewComp(demo.FakeCompetitor):
        def sitemap_urls_from(self, url):
            return super().sitemap_urls_from(url) + (["https://ourama.fr/blog/ia-avocat"] if "post" in url else [])

        def fetch(self, url, user_agent=None):
            return Fetched(url, 200, {}, "<html><body><h1>Agence</h1><p>Pack à 1 490 € HT par mois. Résultats "
                                          "garantis ou remboursés.</p></body></html>", 100)

    ctx2 = factory()
    ctx2.today = ctx.today + timedelta(days=7)
    ctx2.dataforseo = RankDFS()
    ctx2.site.for_site = lambda u: NewComp(u)
    competitor_watch.run(ctx2)
    w = competitor_watch.latest(db)
    o = w["sites"]["Ourama"]
    assert o["nouvelles_pages"] == ["https://ourama.fr/blog/ia-avocat"]
    assert any("1 490 €" in c for c in o["changements_offre"]) and any("garantis" in c for c in o["changements_offre"])
    assert w["semaine_precedente"] == ctx.today.isoformat()

    # transmis au Director, à l'Analyst, au Strategist ; page « Concurrents »
    fa = competitor_watch.for_agents(db)
    assert fa["alerte"] and fa["trous"]
    from seo_platform.agents import content_strategist

    assert "veille_concurrents" in content_strategist._context_block(ctx2, None)
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get("/concurrents", auth=("damien", "pw")).text
    assert "Positions sur tes requêtes clés" in page and "ourama.fr" in page and "pas dans ta liste" in page
    assert "Qui paie Google Ads" in page and "Confirmer" in page

    # un clic : confirmé, ou refusé (plus jamais redeviné, on attend l'adresse de Damien)
    client.post("/concurrents/confirmer", data={"nom": "Ourama", "ok": "0"}, auth=("damien", "pw"),
                follow_redirects=False)
    assert competitor_watch.latest(db)["domaines"]["Ourama"]["refuses"] == ["ourama.fr"]
    assert competitor_watch.resolve_domains(ctx2)["Ourama"]["domaine"] == ""
    save_profile(db, get_profile(db) | {"sites_concurrents": ["https://www.hendy.fr/", "https://ourama.com/"]})
    assert competitor_watch.resolve_domains(ctx2)["Ourama"] == {"domaine": "ourama.com", "source": "Damien"}
    db.set_kv(competitor_watch.DOMAINS_KEY, json.dumps({"Hendy": {"domaine": "hendy.io",
                                                                  "source": "trouvé automatiquement (à confirmer)"}}))
    assert competitor_watch.confirm_domain(db, "Hendy", True)
    assert json.loads(db.get_kv(competitor_watch.DOMAINS_KEY))["Hendy"]["source"] == "confirmé par Damien"


def test_authority_agent(env):
    import json
    from datetime import timedelta

    from seo_platform import ai_visibility, keywords, leads
    from seo_platform.agents import authority
    from seo_platform.sources.site import Fetched

    settings, db, llm, factory = env
    ctx = factory()

    class FakeBing:
        def __init__(self, doms):
            self.doms = doms

        def linking_domains(self):
            return {d: [{"source": f"https://{d}/page", "cible": SITE, "ancre": "SEO Scale"}] for d in self.doms}

    class Seller(FakeSite):
        def fetch(self, url, user_agent=None):
            if "blog-annuaire.fr" in url:
                return Fetched(url, 200, {}, "<html><body>Publier un article sponsorisé : 90 €</body></html>", 50)
            return super().fetch(url, user_agent)

    ctx.bing = FakeBing(["annuaire-a.fr"])
    ctx.site = Seller()
    # sources des IA et du résumé IA de Google -> cibles
    ai_visibility.ensure_schema(db)
    with db.tx() as c:
        c.execute("INSERT INTO ai_checks (created_at, day, engine, famille, question, essai, sources_json, score_json) "
                  "VALUES ('x', ?, 'ChatGPT', 'commerciale', 'Quelle agence SEO pour avocat ?', 1, ?, ?)",
                  (ctx.today.isoformat(), json.dumps([{"url": "https://www.village-justice.com/a", "title": "VJ"},
                                                      {"url": "https://annuaire-a.fr/x", "title": "A"}]),
                   json.dumps({"cite": False, "rang": None, "lien_site": False, "concurrents": [], "domaines": []})))
    db.set_kv(keywords.SERP_CACHE_KEY, json.dumps({"référencement avocat": {"jour": ctx.today.isoformat(),
              "resultats": [{"url": "https://www.legalplace.fr/x", "titre": "LP"}],
              "reponse_ia_google": {"sources_citees": ["village-justice.com"]}}}))

    cands = {c["domaine"]: c for c in authority.candidates(ctx, {"annuaire-a.fr"})}
    assert cands["village-justice.com"]["score"] >= 6 and "annuaire-a.fr" not in cands  # déjà en lien : exclu
    assert "legalplace.fr" in cands

    # client signé depuis 45 jours -> demande d'avis (une seule fois)
    leads.add(db, day=(ctx.today - timedelta(days=60)).isoformat(), source=next(iter(leads.SOURCES)),
              canal="cal.com", statut="signe",
              matiere="Droit de la famille", ville="Lyon")

    done = authority.run(ctx)
    a = authority.latest(db)
    props = db.list_proposals(status="pending", kind=authority.KIND)
    titles = " ".join(p["title"] for p in props)
    assert "Village de la Justice" in titles and "Le Petit Juriste" in titles and "avis" in titles
    assert "Blog annuaire" not in titles and a["refuses"][0]["domaine"] == "blog-annuaire.fr"  # vendeur de liens
    assert a["kpis"]["sites_qui_te_citent"] == 1 and a["plan"]["contenu_aimant"]
    assert "rendre_plan_autorite" in " ".join(n for n, _ in llm.calls)
    assert authority.run(ctx) == []  # une fois par semaine
    assert not authority.review_requests(ctx)  # avis déjà demandé

    # validé -> envoyé -> relance à J+10 -> lien vu par Bing = obtenu ; pas de recontact avant 6 mois
    vj = next(p for p in props if "Village" in p["title"])
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.post(f"/p/{vj['id']}/decision", data={"verdict": "approve", "comment": ""}, auth=("damien", "pw"),
                follow_redirects=False)
    assert "Envoyé" in client.get("/", auth=("damien", "pw")).text
    client.post(f"/p/{vj['id']}/fait", auth=("damien", "pw"), follow_redirects=False)
    assert db.get_proposal(vj["id"])["status"] == "applied"
    assert authority.register(db)["village-justice.com"]["statut"] == "envoye"
    later = ctx.today + timedelta(days=12)
    db._conn.execute("UPDATE proposals SET applied_at = ? WHERE id = ?", ((ctx.today - timedelta(days=12)).isoformat(),
                                                                         vj["id"]))
    db._conn.commit()
    assert authority.follow_ups(db, ctx.today)[0]["id"] == vj["id"]
    ctx2 = factory()
    ctx2.today = ctx.today + timedelta(days=7)
    ctx2.bing = FakeBing(["annuaire-a.fr", "village-justice.com"])
    ctx2.site = Seller()
    done = authority.run(ctx2)
    assert any("village-justice.com" in x for x in done)
    assert db.get_proposal(vj["id"])["payload"]["resultat"] == "obtenu"
    assert authority.latest(db)["liens"]["gagnes"] == ["village-justice.com"]
    assert "village-justice.com" not in {c["domaine"] for c in authority.candidates(ctx2, set())}

    # résultat noté à la main + page Autorité
    other = next(p for p in props if "Petit Juriste" in p["title"])
    assert authority.set_result(db, other["id"], "refus") and authority.register(db)["lepetitjuriste.fr"]["statut"] == "refus"
    page = client.get("/autorite", auth=("damien", "pw")).text
    assert "Registre des contacts" in page and "Baromètre" in page and "à créer" in page
    assert "Village de la Justice" in client.get(f"/p/{vj['id']}", auth=("damien", "pw")).text

    # apprend de ses résultats : bilan par type, sans réponse automatique à J+30, relu par l'enquête
    db.decide(other["id"], "approve")
    db.update_payload(other["id"], {k: v for k, v in db.get_proposal(other["id"])["payload"].items()
                                    if k != "resultat"})
    authority.mark_sent(db, other["id"], ctx.today.isoformat())
    db._conn.execute("UPDATE proposals SET applied_at = ? WHERE id = ?",
                     ((ctx.today - timedelta(days=31)).isoformat(), other["id"]))
    db._conn.commit()
    assert authority.close_silent(db, ctx.today) == [other["title"]]
    rec = authority.track_record(db)
    assert sum(v["envoyes"] for v in rec["par_type"].values()) == 2
    assert sum(v["obtenus"] for v in rec["par_type"].values()) == 1
    assert {r["resultat"] for r in rec["derniers_resultats"]} == {"obtenu", "sans_reponse"}
    ctx3 = factory()
    ctx3.today = ctx.today + timedelta(days=14)
    authority.run(ctx3)
    prompt = [pr for n, pr in llm.calls if n == "run_agent:rendre_plan_autorite"][-1]
    assert "Ce qui a marché ou pas avec Damien" in prompt and "sans_reponse" in prompt

    # export « Liens » de la Search Console (CSV ou zip) : fusionné avec Bing
    import io
    import zipfile

    csv_fr = "Site;Pages sources\nhttps://www.droit-et-web.fr/;12\nannuaire-a.fr;3\nseo-avocat.fr;40\nnimporte quoi;x\n"
    assert authority.import_gsc_links(db, csv_fr.encode(), ctx.today.isoformat()) == 2
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Principaux sites.csv", "Site,Pages\ndroit-et-web.fr,12\nblog-juridique.fr,1\n")
    r = client.post("/autorite/liens", files={"fichier": ("liens.zip", buf.getvalue(), "application/zip")},
                    auth=("damien", "pw"), follow_redirects=False)
    assert r.headers["location"] == "/autorite?import=2"
    ctx3.bing = FakeBing(["annuaire-a.fr"])
    lk = authority.links(ctx3, {})
    assert lk["nombre"] == 3 and lk["vus_par_google_seulement"] == ["blog-juridique.fr", "droit-et-web.fr"]
    ctx3.bing = None
    assert authority.links(ctx3, {})["sources"][0].startswith("Search Console")
    page = client.get("/autorite?import=2", auth=("damien", "pw")).text
    assert "Ce qui marche avec toi" in page and "2 site(s) lu(s)" in page


def test_conversion_agent(env):
    from datetime import timedelta

    from seo_platform import leads
    from seo_platform.agents import conversion
    from seo_platform.demo import FakeCalCom, FakeClarity, FakeGA4
    from seo_platform.sources.clarity import parse

    settings, db, llm, factory = env
    ctx = factory()
    ctx.ga4, ctx.clarity, ctx.calcom = FakeGA4(), FakeClarity(), FakeCalCom()

    # Clarity : parseur tolérant, relevé quotidien cumulé (2 appels par jour au plus)
    rows = parse([{"metricName": "Traffic", "information": [{"totalSessionCount": "9", "URL": "https://x.fr/a",
                                                             "Device": "Mobile"}]},
                  {"metricName": "Dead Click Count", "information": [{"URL": "https://x.fr/a", "Device": "Mobile",
                                                                      "inconnu": "3.5"}]}], ("URL", "Device"))
    assert rows == [{"URL": "https://x.fr/a", "Device": "Mobile", "sessions": 9.0, "sessions_robots": 0,
                     "pages_par_session": None, "clics_morts": 3.5}]
    assert conversion.collect_clarity(ctx) and ctx.clarity.calls == 2
    assert conversion.collect_clarity(ctx) == [] and ctx.clarity.calls == 2  # une fois par jour
    cp = conversion.clarity_pages(db, ctx.today - timedelta(days=28), ctx.today)
    assert cp["/"]["sessions"] == 55 and cp["/"]["par_appareil"]["Mobile"]["defilement"] == 38.0
    assert cp["/"]["clics_rage"] == round((4.2 * 40 + 0.8 * 15) / 55, 1)

    # registre : non venus et raison des analyses perdues
    for st, raison in (("faite", ""), ("perdu", "prix"), ("perdu", "prix"), ("absent", ""), ("signe", "")):
        leads.add(db, day=(ctx.today - timedelta(days=10)).isoformat(), source="google", canal="cal.com",
                  statut=st, raison=raison)
    assert leads.summary(db, ctx.today)["objections_90_jours"] == {"Prix": 2}

    # entonnoir : fuite principale
    fun = conversion.funnel(ctx)
    assert fun["etapes"]["clics_reserver"] == 17 and fun["etapes"]["non_venus"] == 1
    assert fun["fuite_principale"] == "reserver_par_visite" and "ctr_google" in fun["ecart_au_repere"]

    # garde-fous du code
    prof = {"places_annoncees": "2 places restantes 2026"}
    assert "urgence" in conversion.guard({"texte_nouveau": "Dernière chance !"}, "", prof)
    assert "avis" in conversion.guard({"texte_nouveau": "Noté 4,9/5 par nos clients"}, "", prof)
    assert "places" in conversion.guard({"texte_nouveau": "Plus que 3 places"}, "", prof)
    assert conversion.guard({"texte_nouveau": "Encore 2 places en 2026"}, "", prof) == ""
    assert "introuvable" in conversion.guard({"texte_actuel": "absent", "texte_nouveau": "x"}, "texte", prof)

    # semaine : diagnostic, 1 test créé (l'autre écarté pour fausse urgence), relu par le Legal Reviewer
    done = conversion.run(ctx)
    c = conversion.latest(db)
    props = db.list_proposals(status="pending", kind=conversion.KIND)
    assert len(props) == 1 and "objection annuaires" in props[0]["title"] and props[0]["compliance"]
    assert c["refuses"][0]["raison"].startswith("fausse urgence") and "1 test" in done[0]
    assert c["apres_clic"]["objections_90j"] == {"Prix": 2} and c["apres_clic"]["taux_non_venus"] == 0.2
    assert c["apres_clic"]["types_rendez_vous"][0]["duree_min"] == 30
    assert "ConversionReport" in [n for n, _ in llm.calls]
    assert conversion.run(ctx) == []  # une fois par semaine

    # validé -> C'est fait -> mesuré à J+28 ; page en test = pas de nouveau test dessus
    client = TestClient(create_app(settings, db, context_factory=factory))
    pid = props[0]["id"]
    client.post(f"/p/{pid}/decision", data={"verdict": "approve", "comment": ""}, auth=("damien", "pw"),
                follow_redirects=False)
    assert "C'est fait" in client.get("/", auth=("damien", "pw")).text
    client.post(f"/p/{pid}/fait", auth=("damien", "pw"), follow_redirects=False)
    assert db.get_proposal(pid)["status"] == "applied"
    assert [p["id"] for p in conversion.running_tests(db)] == [pid]
    applied = ctx.today - timedelta(days=31)
    db._conn.execute("UPDATE proposals SET applied_at = ? WHERE id = ?", (applied.isoformat(), pid))
    db._conn.commit()
    ctx.ga4 = FakeGA4(boost_after=applied)
    msgs = conversion.measure(ctx)
    m = db.get_proposal(pid)["payload"]["mesure"]
    assert m["clic_reserver"]["verdict"] == "amelioration" and "mesuré à J+28" in msgs[0]
    assert conversion.learnings(db)[-1]["resultat"] == "amelioration" and conversion.measure(ctx) == []
    assert conversion.verdict((2, 40), (6, 45))["verdict"] == "pas_concluant"
    assert m["clic_reserver"]["reste_du_site"]["evolution"] == 0.0 and m["clic_reserver"]["effet_net"] > 1
    # tout le site double (saison) : la page qui double aussi n'est pas un succès du test
    v = conversion.verdict((12, 600), (24, 600), control=((50, 2000), (100, 2000)))
    assert v["verdict"] == "pas_de_difference" and v["effet_net"] == 0.0 and "déduit" in v["explication"]
    assert conversion.verdict((12, 600), (24, 600))["verdict"] == "amelioration"  # sans comparaison : faux succès

    # liens cal.com marqués par page -> page d'origine des rendez-vous
    from seo_platform.sources.site import Fetched

    class CalSite(FakeSite):
        def fetch(self, url, user_agent=None):
            if url.endswith("/contact"):
                return Fetched(url, 200, {}, '<a href="https://cal.com/seo-scale/analyse?x=1">RDV</a>'
                               '<a href="https://cal.com/seo-scale/analyse?utm_content=contact">RDV</a>', 50)
            return super().fetch(url, user_agent)

    ctx.site = CalSite()
    links = conversion.cta_links(ctx, [SITE + "contact"])
    assert links[0]["liens_calcom"] == 2 and not links[0]["ok"]
    assert links[0]["a_marquer"][0]["nouveau"] == "https://cal.com/seo-scale/analyse?x=1&utm_source=site&utm_content=contact"
    assert conversion.tagged_link("https://cal.com/a", SITE) == "https://cal.com/a?utm_source=site&utm_content=accueil"
    leads.add(db, day=(ctx.today - timedelta(days=5)).isoformat(), source="inconnue", canal="cal.com",
              page_origine="contact")
    assert conversion.funnel(ctx)["pages"]["/contact"]["rendez_vous"] == 1

    # pages
    html = client.get("/conversion", auth=("damien", "pw")).text
    assert "Fuite principale" in html and "clics de rage" in html and "Consentement" in html
    assert "amelioration" in html
    card = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "Nouveau texte" in card and "Résultat à J+28" in card
    r = leads.list_all(db)[0]
    client.post(f"/rendez-vous/{r['id']}", data={"raison": "timing"}, auth=("damien", "pw"), follow_redirects=False)
    assert "Pourquoi perdu" in client.get("/rendez-vous", auth=("damien", "pw")).text
    assert "Conversion" in client.get("/equipe/conversion", auth=("damien", "pw")).text


def test_budget_caps_light_model_and_staggered_weekly_tasks(env, monkeypatch):
    from types import SimpleNamespace

    from seo_platform import costs, llm as llm_mod

    settings, db, fake, factory = env
    # 1. Plafond par passage : refus avant l'appel, réserve gardée pour le rapport du Director
    monkeypatch.setenv("ANTHROPIC_MAX_USD_PER_RUN", "1")
    monkeypatch.setenv("ANTHROPIC_MAX_USD_PER_MONTH", "100")
    costs._buffer.clear()
    costs.begin_run(db, date(2026, 12, 10))
    costs.track("anthropic", "claude-opus-5-5", 100_000, 15_000)  # 0,70 $
    with pytest.raises(costs.BudgetExceeded):
        costs.check("ContentBrief")
    costs.check("DirectorDaily")  # la réserve passe
    with pytest.raises(llm_mod.LLMError, match="plafond du passage"):
        llm_mod._check_budget("agent:terminer_journee")
    # 2. Plafond mensuel : tient compte de ce qui est déjà enregistré
    costs.flush(db, 1, date(2026, 12, 10))
    monkeypatch.setenv("ANTHROPIC_MAX_USD_PER_MONTH", "0.9")
    costs.begin_run(db, date(2026, 12, 11))
    with pytest.raises(costs.BudgetExceeded, match="mois"):
        costs.check("ContentBrief")
    assert costs.summary(db, date(2026, 12, 11))["plafond_mois_usd"] == 0.9
    costs.end_run()
    costs.check("ContentBrief")  # hors passage : pas de plafond
    monkeypatch.delenv("ANTHROPIC_MAX_USD_PER_MONTH")

    # 3. Modèle léger pour les tâches simples, cache automatique dans la boucle d'agent
    c = llm_mod.ClaudeLLM.__new__(llm_mod.ClaudeLLM)
    c.model, c.light_model = "claude-opus-5-5", "claude-sonnet-5-5"
    assert c.model_for("ComplianceReport") == "claude-sonnet-5-5"
    assert c.model_for("ArticleDraft") == "claude-opus-5-5"
    seen = {}

    def create(**kw):
        seen.update(kw)
        return SimpleNamespace(usage=None, container=None, stop_reason="tool_use",
                               content=[SimpleNamespace(type="tool_use", name="fin", id="t", input={"ok": 1})])
    c.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    c._anthropic = None
    assert llm_mod._run_agent(c, system="s", prompt="p", tools=[], handlers={}, finish_tool="fin") == {"ok": 1}
    assert seen["cache_control"] == {"type": "ephemeral"} and seen["model"] == "claude-opus-5-5"

    # 4. Par défaut toutes les tâches hebdomadaires dues tournent (seule limite : le plafond du mois)
    costs._buffer.clear()
    result = run_once(factory())
    assert not any(d.startswith("Reporté à demain") for d in result["done"])
    from seo_platform.agents import authority, competitor_watch
    assert not competitor_watch.is_due(db, date.today()) and not authority.is_due(db, date.today())


def test_webflow_auto_apply_schema_alts_and_publish(env):
    from seo_platform.agents import technical_seo

    settings, db, llm, factory = env
    settings.webflow_token = "t"
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, str(request.url), request.content))
        path = request.url.path
        if path == "/v2/sites/site/pages":
            return httpx.Response(200, json={"pages": [{"id": "home", "slug": "", "publishedPath": "/"},
                                                       {"id": "pc", "slug": "contact", "publishedPath": "/contact"},
                                                       {"id": "pb", "slug": "referencement-avocat",
                                                        "publishedPath": "/blog/referencement-avocat"}],
                                             "pagination": {"total": 3}})
        if path == "/v2/sites/site/assets":
            return httpx.Response(200, json={"assets": [{"id": "as1", "hostedUrl":
                                  "https://cdn.prod.website-files.com/site/abc_b.webp"}], "pagination": {"total": 1}})
        if path == "/v2/sites/site/custom_domains":
            return httpx.Response(200, json={"customDomains": [{"id": "dom1", "url": "www.seo-avocat.fr"}]})
        return httpx.Response(200, json={"ok": True})

    wf = Webflow("t", "site", http=httpx.Client(base_url="https://api.webflow.com/v2",
                                                 transport=httpx.MockTransport(handler)))
    run_once(factory())
    # Carte groupée du jour : balises + textes alternatifs, rien en carte « à la main » pour ces problèmes
    from seo_platform.agents import tech_api
    bundle = db.list_proposals(status="pending", kind="tech_bundle")[0]
    items = bundle["payload"]["items"]
    tags = [it for it in items if it["type"] == "balises"]
    alts = [it for it in items if it["type"] == "alt"]
    assert tags and alts and all(len(t["title"]) <= 60 for t in tags)
    assert not any(p["payload"].get("code") in tech_api.API_CODES for p in db.list_proposals(kind="tech_fix"))
    # Correction demandée : nouvelle carte, retour de Damien transmis
    db.decide(bundle["id"], "revise", "Garde la marque SEO Scale à la fin")
    bundle = db.get_proposal(tech_api.revise(factory(), db.get_proposal(bundle["id"])))
    assert "Garde la marque" in [c for c in llm.calls if c[0] == "TagFixes"][-1][1]
    items = bundle["payload"]["items"]
    ai = next(i for i, it in enumerate(items) if it["type"] == "alt")
    items[ai]["src"] = "https://cdn.prod.website-files.com/site/abc_b-p-500.webp"  # variante responsive
    db.update_payload(bundle["id"], bundle["payload"] | {"items": items})
    client = TestClient(create_app(settings, db, context_factory=factory))
    html = client.get(f"/p/{bundle['id']}", auth=("damien", "pw")).text
    assert 'form="decision-form"' in html and "Balises" in html and "Appliquer la sélection dans Webflow" in html
    assert f'name="title_' in html and 'data-max="60"' in html
    # Damien décoche l'image puis la recoche : ici on garde tout sauf une éventuelle 2e image
    extra_alts = [i for i, it in enumerate(items) if it["type"] == "alt" and i != ai]
    db.update_payload(bundle["id"], bundle["payload"] | {"items": items})
    ti = next(i for i, it in enumerate(items) if it["type"] == "balises")
    form = {f"title_{ti}": "Référencement avocat : le guide | SEO Scale"} | {f"raison_{i}": "Image décorative" for i in extra_alts}
    tech_api.apply_review(db, bundle["id"], {i for i in range(len(items)) if i not in extra_alts}, form, "2026-12-11")
    bundle = db.get_proposal(bundle["id"])
    assert bundle["payload"]["items"][ti]["title"] == "Référencement avocat : le guide | SEO Scale"
    assert "modifie_par_damien" in bundle["payload"]["items"][ti]
    msg = publisher.apply(db, settings, db.decide(bundle["id"], "approve"), webflow=wf)
    puts = [c for c in calls if c[0] == "PUT" and "/v2/pages/" in c[1]]
    assert ("PUT", "https://api.webflow.com/v2/pages/pb") in [(m, u) for m, u, _ in puts]
    assert b"openGraph" in puts[0][2] and "Balises corrigées sur 1 page(s)" in msg
    assert ("PATCH", "https://api.webflow.com/v2/assets/as1") in [(m, u) for m, u, _ in calls]
    assert "En attente de publication" in msg
    att = tech_api._attempts(factory())
    assert att[f"title_trop_long|{tags[0]['url']}"] == 1  # deux essais sans effet : repasse à la main

    # JSON-LD écrit dans le champ de balisage de la page (API bêta)
    pid = technical_seo.propose_schema(factory(), SITE + "contact")
    msg = publisher.apply(db, settings, db.decide(pid, "approve"), webflow=wf)
    put = [c for c in calls if c[1] == "https://api.webflow.com/beta/pages/pc/schema-markup"]
    assert put and b"jsonLdSchema" in put[0][2] and "Données structurées ajoutées" in msg
    assert len(publisher.pending_publish(db)) == 2
    # Pas de vérification « encore présent » tant que ce n'est pas publié
    run_once(factory())
    assert db.get_proposal(pid)["status"] == "applied"

    # Bouton « Publier dans Webflow » : tout le site (deux pages concernées), file vidée
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get("/", auth=("damien", "pw")).text
    assert "Publier dans Webflow" in page and "Tout le site sera publié" in page
    msg = publisher.publish(db, settings, webflow=wf)
    pub = [c for c in calls if c[1].endswith("/sites/site/publish")][-1]
    assert b"dom1" in pub[2] and b"pageId" not in pub[2] and "Site publié" in msg
    assert publisher.pending_publish(db) == [] and "Publié le" in db.get_proposal(pid)["apply_result"]
    # Après deux corrections par l'API sans effet, le problème repasse en carte « à faire à la main »
    issue = {"code": "title_trop_long", "url": tags[0]["url"], "gravite": "mineur"}
    assert tech_api.handled_by_api(factory(), issue)
    db.set_kv(tech_api.ATTEMPTS_KEY, '{"title_trop_long|%s": 2}' % tags[0]["url"])
    assert not tech_api.handled_by_api(factory(), issue)
    settings.webflow_token = ""
    assert not tech_api.handled_by_api(factory(), issue)  # sans Webflow : comme avant


def test_webflow_session_brief(env):
    settings, db, llm, factory = env
    run_once(factory())
    links = db.list_proposals(status="pending", kind="internal_links")
    fixes = db.list_proposals(status="pending", kind="tech_fix")
    for p in (links + fixes)[:2]:
        db.decide(p["id"], "approve")
    client = TestClient(create_app(settings, db, context_factory=factory))
    assert "séance Webflow" in client.get("/", auth=("damien", "pw")).text
    text = client.get("/seance-webflow", auth=("damien", "pw")).text
    assert "Séance Webflow, site 67703de676cc0636f9d582ca" in text and "## Carte #" in text


def test_tech_via_api_button(env):
    settings, db, llm, factory = env
    run_once(factory())
    from seo_platform.agents import technical_seo
    snap = technical_seo.latest(db)
    ids = technical_seo.fix_cards(factory(), [i for i in snap["issues"] if i["code"] == "alt_manquant"])
    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get(f"/p/{ids[0]}", auth=("damien", "pw")).text
    assert "WEBFLOW_TOKEN" in page and "Corriger via l'API Webflow</button>" not in page
    assert "pas encore activées" in client.get("/technique", auth=("damien", "pw")).text
    settings.webflow_token = "t"
    assert "Corriger via l'API Webflow</button>" in client.get(f"/p/{ids[0]}", auth=("damien", "pw")).text
    r = client.post("/technique/corriger-api", auth=("damien", "pw"), follow_redirects=False)
    bundle = db.list_proposals(status="pending", kind="tech_bundle")[0]
    assert r.headers["location"] == f"/p/{bundle['id']}"
    assert db.get_proposal(ids[0])["status"] == "superseded"
    assert any(it["type"] == "alt" for it in bundle["payload"]["items"])


def test_apply_legal_reviewer_fixes(env):
    import json as _json

    from seo_platform.agents import legal_reviewer

    settings, db, llm, factory = env
    run_once(factory())
    meta = db.list_proposals(status="pending", kind="meta_update")[0]
    client = TestClient(create_app(settings, db, context_factory=factory))
    html = client.get(f"/p/{meta['id']}", auth=("damien", "pw")).text
    assert "Appliquer mes choix" in html and 'name="texte_0"' in html and "accord ?" in html
    # Passage absent mot pour mot : l'IA localise et remplace, puis nouvelle relecture
    r = client.post(f"/p/{meta['id']}/deontologie", data={"appliquer": "0", "texte_0": ""},
                    auth=("damien", "pw"), follow_redirects=False)
    assert r.status_code == 303 and "deonto=" in r.headers["location"]
    after = db.get_proposal(meta["id"])
    assert len(after["payload"]["corrections_deontologie"]) == 1
    body = _json.dumps({k: v for k, v in after["payload"].items() if k != "corrections_deontologie"}, ensure_ascii=False)
    assert "(corrigé)" in body and after["payload"]["url"] == meta["payload"]["url"]
    page = client.get(r.headers["location"], auth=("damien", "pw")).text
    assert "1 correction(s) appliquée(s)" in page and "1 passage(s) introuvable(s)" in page

    # Texte écrit par Damien, remplacé tel quel (sans appel à l'IA)
    after["compliance"]["problemes"][0]["extrait"] = after["payload"]["title"]
    db.update_compliance(meta["id"], after["compliance"])
    n_calls = len([c for c in llm.calls if c[0] == "LegalFixes"])
    client.post(f"/p/{meta['id']}/deontologie", data={"appliquer": "0", "texte_0": "Mon title à moi | SEO Scale"},
                auth=("damien", "pw"))
    after = db.get_proposal(meta["id"])
    assert after["payload"]["title"] == "Mon title à moi | SEO Scale"
    assert len([c for c in llm.calls if c[0] == "LegalFixes"]) == n_calls
    assert after["payload"]["corrections_deontologie"][-1]["par"] == "damien"

    # Désaccord motivé : remarque retirée, gardée comme jurisprudence pour la relecture suivante
    client.post(f"/p/{meta['id']}/deontologie", data={"raison_0": "Ce n'est pas comparatif, c'est un fait."},
                auth=("damien", "pw"))
    after = db.get_proposal(meta["id"])
    assert after["compliance"]["verdict"] == "conforme" and after["compliance"]["contestees"]
    assert legal_reviewer.disagreements(db)[-1]["raison"] == "Ce n'est pas comparatif, c'est un fait."
    legal_reviewer.review(factory(), "test", {"x": "y"})
    assert "Ce n'est pas comparatif" in llm.calls[-1][1]


def _fake_webflow_mcp(log):
    def handler(request: httpx.Request):
        url, path = str(request.url), request.url.path
        log.append((request.method, url, request.content))
        if path == "/.well-known/oauth-protected-resource":
            return httpx.Response(200, json={"authorization_servers": ["https://mcp.webflow.com"]})
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"authorization_endpoint": "https://webflow.com/oauth/authorize",
                                             "token_endpoint": "https://mcp.webflow.com/token",
                                             "registration_endpoint": "https://mcp.webflow.com/register"})
        if path == "/register":
            return httpx.Response(201, json={"client_id": "cli1"})
        if path == "/token":
            return httpx.Response(200, json={"access_token": "at1", "refresh_token": "rt1", "expires_in": 3600})
        if path == "/mcp":
            assert request.headers["authorization"] == "Bearer at1"
            body = json.loads(request.content)
            if body["method"] == "initialize":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
                                      headers={"mcp-session-id": "s1"})
            if body["method"] == "notifications/initialized":
                return httpx.Response(202)
            if body["method"] == "tools/list":
                tools = [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {
                    "actions": {"type": "array"}, "agent_id": {"type": "string"}, "session_id": {"type": "string"},
                    "context": {"type": "string"}}, "required": ["actions", "agent_id", "session_id", "context"]}}
                         for n in ("data_pages_tool", "data_element_tool", "data_sites_tool")]
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools}})
            if body["method"] == "tools/call":
                txt = "[session_id issued]\nsession_id: ses_ABCDEFGHIJKLMNOPQRSTUVWXYZa\nok"
                acts = body["params"]["arguments"].get("actions", [{}])
                if "compress_assets" in acts[0]:
                    txt = json.dumps({"label": "compresser", "action": "compress_assets", "result": {
                        "taskId": "t-1", "status": "pending", "skippedAssetIds": []}})
                elif "get_compression_task" in acts[0]:
                    txt = json.dumps({"label": "suivi", "result": {"taskId": "t-1", "status": "completed", "result": {
                        "format": "webp", "assetsCompressed": 1, "assetsFailed": 0, "previousByteSize": 812000,
                        "compressedByteSize": 140000, "assets": [{"assetId": "6ae4d642644d1ebf6350c986",
                                                                  "status": "compressed"}]}}})
                sse = "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {
                    "content": [{"type": "text", "text": txt}]}}) + "\n\n"
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_webflow_agent_via_mcp(env):
    import json as _json
    import time as _time
    from urllib.parse import parse_qs, urlparse

    from seo_platform.agents import webflow_agent

    settings, db, llm, factory = env
    log = []
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.app.state.mcp_http = _fake_webflow_mcp(log)
    assert "Connecter Webflow" in client.get("/technique", auth=("damien", "pw")).text
    # Autorisation OAuth (une fois) : enregistrement, PKCE, retour, échange du code
    r = client.get("/webflow/mcp/connecter", auth=("damien", "pw"), follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith("https://webflow.com/oauth/authorize")
    assert q["client_id"] == ["cli1"] and q["code_challenge_method"] == ["S256"]
    assert q["redirect_uri"] == [settings.public_url + "/webflow/mcp/retour"]
    r = client.get(f"/webflow/mcp/retour?code=abc&state=mauvais", auth=("damien", "pw"), follow_redirects=False)
    assert "impossible" in r.headers["location"]
    r = client.get("/webflow/mcp/connecter", auth=("damien", "pw"), follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = client.get(f"/webflow/mcp/retour?code=abc&state={state}", auth=("damien", "pw"), follow_redirects=False)
    assert "connect" in r.headers["location"] and "outils" in r.headers["location"]
    assert "Agent Webflow connecté" in client.get("/technique", auth=("damien", "pw")).text
    assert "at1" not in _json.dumps(db.list_proposals(limit=500))  # jeton seulement dans le kv privé

    # Une carte technique validée est appliquée par l'agent, dans les garde-fous, sans publier
    from seo_platform.agents import technical_seo
    snap = technical_seo.latest(db)
    issue = {"code": "h1_multiple", "url": SITE + "contact", "gravite": "mineur", "detail": "2 H1"}
    pid = technical_seo.fix_cards(factory(), [issue])[0]
    client.post(f"/p/{pid}/decision", data={"verdict": "approve"}, auth=("damien", "pw"))
    for _ in range(50):
        if db.get_proposal(pid)["status"] == "applied":
            break
        _time.sleep(0.05)
    p = db.get_proposal(pid)
    assert p["status"] == "applied" and p["payload"]["application_webflow"]["fait"]
    assert p["payload"]["application_webflow"]["modifications"] == [{"outil": "data_element_tool",
                                                                       "actions": ["set_heading_level"]}]
    calls = [_json.loads(c) for m, u, c in log if u.endswith("/mcp") and b"tools/call" in c]
    assert not any("remove_element" in _json.dumps(c) for c in calls)  # refusé avant d'atteindre Webflow
    assert calls[-1]["params"]["arguments"]["session_id"] == "ses_ABCDEFGHIJKLMNOPQRSTUVWXYZa"
    assert "agent_id" not in _json.dumps([t for t in webflow_agent._tools_for_claude(client.app.state and
                                          __import__("seo_platform.sources.webflow_mcp", fromlist=["x"]).WebflowMCP(
                                              db, http=client.app.state.mcp_http))])
    assert any(i["id"] == pid for i in publisher.pending_publish(db))
    page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert "Agent Webflow" in page and "H2" in page


def test_fix_any_detected_problem_with_webflow_agent(env):
    import json as _json
    import time as _time

    from seo_platform.agents import technical_seo, webflow_agent

    settings, db, llm, factory = env
    log = []
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.app.state.mcp_http = _fake_webflow_mcp(log)
    page = client.get("/technique", auth=("damien", "pw")).text
    assert "Corriger avec l'agent Webflow" not in page
    # Connexion
    from urllib.parse import parse_qs, urlparse
    r = client.get("/webflow/mcp/connecter", auth=("damien", "pw"), follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.get(f"/webflow/mcp/retour?code=abc&state={state}", auth=("damien", "pw"), follow_redirects=False)
    # Un problème « mineur » relevé sans carte : bouton sous le problème
    snap = technical_seo.latest(db)
    snap["issues"].append({"code": "h1_multiple", "url": SITE + "contact", "gravite": "mineur", "detail": "2 H1"})
    snap["issues"] = [i for i in snap["issues"] if i["code"] != "h1_absent"]
    from seo_platform import tech_crawl as _tc
    db.set_kv(_tc.SNAPSHOT_KEY, _json.dumps(snap))
    assert not any(p["payload"].get("code") == "h1_multiple" for p in db.list_proposals(kind="tech_fix", limit=100))
    page = client.get("/technique", auth=("damien", "pw")).text
    assert 'action="/technique/agent/h1_multiple"' in page
    assert "Demande du contenu nouveau" in page or "contenu_pauvre" not in str(snap["issues"])
    assert client.post("/technique/agent/contenu_pauvre", auth=("damien", "pw"), follow_redirects=False
                       ).headers["location"].startswith("/technique?msg=")
    r = client.post("/technique/agent/h1_multiple", auth=("damien", "pw"), follow_redirects=False)
    pid = int(r.headers["location"].split("/p/")[1].split("#")[0])
    for _ in range(60):
        if db.get_proposal(pid)["status"] == "applied":
            break
        _time.sleep(0.05)
    p = db.get_proposal(pid)
    assert p["status"] == "applied" and p["payload"]["application_webflow"]["fait"]
    assert p["feedback"] and "page Technique" in p["feedback"]
    assert any(i["id"] == pid for i in publisher.pending_publish(db))
    assert webflow_agent.fix_with_agent(factory(), "h1_absent")[0] is None  # plus de problème de ce type


def test_agent_fixes_missing_alt_texts_in_background(env):
    import json as _json
    import time as _time
    from urllib.parse import parse_qs, urlparse

    from seo_platform import tech_crawl as _tc
    from seo_platform.agents import technical_seo, webflow_agent

    settings, db, llm, factory = env
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    client.app.state.mcp_http = _fake_webflow_mcp([])
    r = client.get("/webflow/mcp/connecter", auth=("damien", "pw"), follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.get(f"/webflow/mcp/retour?code=abc&state={state}", auth=("damien", "pw"), follow_redirects=False)
    src = "https://cdn.prod.website-files.com/67703de676cc0636f9d582ca/677c590cda246e22705b5cd7_damien.webp"
    snap = technical_seo.latest(db)
    snap["issues"] = [i for i in snap["issues"] if i["code"] != "alt_manquant"] + [
        {"code": "alt_manquant", "url": SITE, "gravite": "mineur", "detail": "1 image(s) sur 13", "srcs": [src]}]
    db.set_kv(_tc.SNAPSHOT_KEY, _json.dumps(snap))
    calls = []
    orig = llm.structured

    def flaky(**kw):  # l'IA n'arrive pas à lire l'image : on retombe sur les noms de fichier
        calls.append(bool(kw.get("images")))
        if kw.get("images"):
            raise RuntimeError("image illisible")
        return orig(**kw)
    llm.structured = flaky
    r = client.post("/technique/agent/alt_manquant", auth=("damien", "pw"), follow_redirects=False)
    assert "/p/" in r.headers["location"]
    pid = int(r.headers["location"].split("/p/")[1].split("#")[0])
    for _ in range(60):
        if db.get_proposal(pid)["status"] == "applied":
            break
        _time.sleep(0.05)
    llm.structured = orig
    p = db.get_proposal(pid)
    assert p["payload"].get("alts") and calls == [True, False]  # rédigés en arrière-plan, pas pendant le clic
    from seo_platform.publisher import asset_id_from_url, card_brief
    assert asset_id_from_url(src) == "677c590cda246e22705b5cd7"
    assert "677c590cda246e22705b5cd7" in "\n".join(card_brief(p))
    assert p["status"] == "applied"
    # Un agent resté « en cours » après un redémarrage peut être relancé
    db.update_payload(pid, p["payload"] | {"application_en_cours": "2026-01-01T00:00:00+00:00"})
    assert not webflow_agent._running(db.get_proposal(pid))


def test_compress_heavy_images_with_confirmation(env):
    import json as _json
    import time as _time
    from urllib.parse import parse_qs, unquote, urlparse

    from seo_platform import tech_crawl as _tc
    from seo_platform.agents import image_compress, technical_seo

    settings, db, llm, factory = env
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    log = []
    client.app.state.mcp_http = _fake_webflow_mcp(log)
    r = client.get("/webflow/mcp/connecter", auth=("damien", "pw"), follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.get(f"/webflow/mcp/retour?code=abc&state={state}", auth=("damien", "pw"), follow_redirects=False)
    cdn = "https://cdn.prod.website-files.com/67703de676cc0636f9d582ca/"
    png = cdn + "6ae4d642644d1ebf6350c986_strategie-2.png"
    webp = cdn + "677c590cda246e22705b5cd7_profil.webp"
    snap = technical_seo.latest(db)
    snap["issues"] += [
        {"code": "image_lourde", "url": SITE, "gravite": "important", "detail": "x",
         "images": [{"src": png, "ko": 812, "type": "image/png"}, {"src": webp, "ko": 420, "type": "image/webp"}]},
        {"code": "image_lourde", "url": SITE + "contact", "gravite": "important", "detail": "x",
         "images": [{"src": png, "ko": 812, "type": "image/png"}]}]
    db.set_kv(_tc.SNAPSHOT_KEY, _json.dumps(snap))
    old_style = {"issues": [{"code": "image_format", "url": SITE, "gravite": "mineur",
                             "detail": "6ae4d642644d1ebf6350c986_strategie-2.png (812 Ko), logo.svg (120 Ko)"}]}
    assert [c["asset_id"] for c in image_compress.candidates(old_style)] == ["6ae4d642644d1ebf6350c986"]
    cands = image_compress.candidates(snap)
    assert [c["asset_id"] for c in cands] == ["6ae4d642644d1ebf6350c986", "677c590cda246e22705b5cd7"]
    assert cands[0]["pages"] == [SITE, SITE + "contact"]
    page = client.get("/technique", auth=("damien", "pw")).text
    assert "Compresser en WebP" in page and "ne garde pas l'original" in page and "Redimensionner et remplacer" in page
    # Sans la case cochée : rien ne part chez Webflow
    r = client.post("/technique/compresser-images", auth=("damien", "pw"), follow_redirects=False)
    assert "Coche" in unquote(r.headers["location"])
    assert not any(b"compress_assets" in c for m, u, c in log)
    r = client.post("/technique/compresser-images", data={"je_comprends": "oui"}, auth=("damien", "pw"),
                    follow_redirects=False)
    assert "lancée sur 1 image" in unquote(r.headers["location"])
    sent = [_json.loads(c) for m, u, c in log if b"compress_assets" in c][0]
    assert sent["params"]["arguments"]["actions"][0]["compress_assets"]["asset_ids"] == ["6ae4d642644d1ebf6350c986"]
    for _ in range(80):
        if image_compress.state(db).get("statut") == "terminé":
            break
        _time.sleep(0.05)
    st = image_compress.state(db)
    assert st["statut"] == "terminé" and st["compressees"] == 1 and st["avant_ko"] == 812
    assert any(i["id"] == "compression" for i in publisher.pending_publish(db))
    assert "/technique#images" in client.get("/", auth=("damien", "pw")).text
    assert "Compression terminée" in client.get("/technique", auth=("damien", "pw")).text
    # L'agent Webflow, lui, ne peut jamais compresser
    from seo_platform.agents import webflow_agent
    assert any(f in "compress_assets" for f in webflow_agent.FORBIDDEN)


def test_orphan_page_links_reviewed_then_placed_without_ai(env, monkeypatch):
    import json as _json
    import time as _time

    from seo_platform.agents import link_inserter, technical_seo
    from seo_platform.sources import webflow_mcp

    settings, db, llm, factory = env
    run_once(factory())
    snap = technical_seo.latest(db)
    orphans = [i["url"] for i in snap["issues"] if i["code"] == "orpheline"]
    assert orphans
    target = orphans[0]

    # Faux Webflow : une page, un paragraphe simple qui contient la phrase validée
    phrase = "Un cabinet de droit de la famille a doublé ses demandes de rendez-vous en neuf mois grâce au SEO local."
    state = {"inserted": None, "removed": [], "calls": []}
    orig_p = {"id": {"component": "pg1", "element": "p-old"}, "type": "Paragraph", "styleNames": ["text-body"],
              "children": [{"type": "String", "textContent": "Intro. " + phrase + " Suite du texte."}]}

    def fake_call(self, name, args):
        state["calls"].append((name, args))
        a = args["actions"][0]
        if "list_pages" in a:
            return _json.dumps({"result": {"pages": [{"id": "pg1", "publishedPath": "/blog/referencement-avocat"}]}})
        if "query_elements" in a:
            items = [] if "p-old" in state["removed"] else [orig_p]
            if state["inserted"]:
                items.append({"id": {"component": "pg1", "element": "p-new"}, "type": "Paragraph",
                              "styleNames": ["text-body"], "children": [
                                  {"type": "String", "textContent": "x"}, {"type": "Link", "children": []}]})
            return _json.dumps({"result": [{"data": [{"matches": items}]}]})
        if "build_label" in a:
            state["inserted"] = a["html"]
            return _json.dumps({"result": "ok"})
        if "remove_element" in a:
            state["removed"].append(a["remove_element"]["id"]["element"])
            return "{}"
        return "{}"
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "call", fake_call)
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "connected", property(lambda self: True))

    client = TestClient(create_app(settings, db, context_factory=factory))
    page = client.get("/technique", auth=("damien", "pw")).text
    assert "/technique/liens/orpheline" in page
    pid = technical_seo.propose_orphan_links(factory(), target)
    assert pid
    p = db.get_proposal(pid)
    assert p["kind"] == "internal_links" and p["payload"]["orpheline"]
    assert len(p["payload"]["suggestions"]) == 1  # la phrase inventée est écartée par le code
    html_page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert 'name="nouvelle_phrase_0"' in html_page and "orpheline" in html_page
    # Damien corrige l'ancre et la phrase, puis valide
    new = phrase[:-1] + ", comme le montre notre étude de cas."
    client.post(f"/p/{pid}/decision", data={"verdict": "approve", "groupe": "1", "garder": "0",
                                            "nouvelle_phrase_0": new, "ancre_0": "notre étude de cas"},
                auth=("damien", "pw"))
    for _ in range(60):
        if db.get_proposal(pid)["status"] == "applied":
            break
        _time.sleep(0.05)
    p = db.get_proposal(pid)
    assert p["payload"]["suggestions"][0]["modifie_par_damien"]["ancre"]["damien"] == "notre étude de cas"
    assert p["status"] == "applied", p["apply_result"]
    target_path = urlparse(target).path
    assert state["inserted"] == ('<p class="text-body">Intro. ' + html.escape(new[:new.index("notre étude")])
                                 + f'<a href="{target_path}" class="link-underline">notre étude de cas</a>.'
                                 + ' Suite du texte.</p>')
    assert state["removed"] == ["p-old"]
    assert not any(n == "data_sites_tool" for n, _ in state["calls"])  # jamais de publication
    assert any(i["id"] == pid for i in publisher.pending_publish(db))
    assert link_inserter.build_html("a b c", "zzz", "x", "x", "/", []) is None


def test_invalid_jsonld_replaced_edited_and_old_block_removed(env, monkeypatch):
    import json as _json
    import time as _time

    from seo_platform.agents import embed_cleanup, technical_seo
    from seo_platform.sources import webflow_mcp

    settings, db, llm, factory = env
    run_once(factory())
    code = ('<div>garde</div><script type="application/ld+json">{"@type": "Org",}</script>'
            '<script type="application/ld+json">{"@type": "WebPage"}</script>')
    new, n = embed_cleanup.strip_invalid(code)
    assert n == 1 and '"WebPage"' in new and "garde" in new and '"Org"' not in new
    calls = []

    def fake_call(self, name, args):
        calls.append((name, args))
        a = args["actions"][0]
        if "list_pages" in a:
            return _json.dumps({"pages": [{"id": "pg1", "publishedPath": "/etude-de-cas-maitre-valerie-cama"}]})
        if "query_elements" in a:
            return _json.dumps({"data": [{"matches": [{"id": {"component": "pg1", "element": "e1"}, "type": "HtmlEmbed"}]}]})
        if "get_settings" in a:
            return _json.dumps({"data": {"matches": [{"key": "code", "value": code}]}})
        return "{}"
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "call", fake_call)
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "connected", property(lambda self: True))
    client = TestClient(create_app(settings, db, context_factory=factory))
    for p in db.list_proposals(kind="schema_markup", limit=50):
        db.set_status(p["id"], "superseded")
    db._conn.execute("DELETE FROM proposals WHERE kind = 'schema_markup'")
    pid = technical_seo.propose_schema(factory(), SITE + "etude-de-cas-maitre-valerie-cama", replace_invalid=True)
    page = client.get(f"/p/{pid}", auth=("damien", "pw")).text
    assert 'name="jsonld_edit"' in page and "illisible" in page
    r = client.post(f"/p/{pid}/decision", data={"verdict": "approve", "jsonld_edit": "{pas du json"},
                    auth=("damien", "pw"))
    assert r.status_code == 400 and db.get_proposal(pid)["status"] == "pending"
    edited = '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Organization", ' \
             '"name": "SEO Scale", "aggregateRating": {"ratingValue": 5}}</script>'
    client.post(f"/p/{pid}/decision", data={"verdict": "approve", "jsonld_edit": edited}, auth=("damien", "pw"))
    p = db.get_proposal(pid)
    assert p["payload"]["modifie_par_damien"] and "aggregateRating" not in p["payload"]["jsonld"]
    for _ in range(60):
        if db.get_proposal(pid)["payload"].get("nettoyage"):
            break
        _time.sleep(0.05)
    assert "1 bloc(s)" in db.get_proposal(pid)["payload"]["nettoyage"]
    sets = [a for n, a in calls if "set_settings" in a["actions"][0]]
    assert sets and '"Org"' not in sets[0]["actions"][0]["set_settings"]["operations"][0]["settings"][0]["static_text"]["value"]
    # Boutons de liens pour les pages trop profondes / sans lien vers une page qui vend
    assert client.post("/technique/liens/nimporte", auth=("damien", "pw")).status_code == 404
    assert client.post("/technique/liens/profondeur", auth=("damien", "pw"), follow_redirects=False).status_code == 303


def test_page_additions_booking_button_and_section(env, monkeypatch):
    import json as _json
    import time as _time

    from seo_platform.agents import page_insert
    from seo_platform.sources import webflow_mcp

    settings, db, llm, factory = env
    run_once(factory())
    phrase = "Un cabinet de droit de la famille a doublé ses demandes de rendez-vous en neuf mois grâce au SEO local."
    st = {"html": [], "inserted": False}

    def fake_call(self, name, args):
        a = args["actions"][0]
        if "list_pages" in a:
            return _json.dumps({"pages": [{"id": "pg1", "publishedPath": "/blog/referencement-avocat"},
                                          {"id": "home", "publishedPath": "/"}]})
        if "query_elements" in a:
            q = a["query_elements"]["queries"][0]["element_filter"]
            if q.get("type") == "Link":
                return _json.dumps({"matches": [
                    {"id": {"component": "home", "element": "l1"}, "type": "Link", "styleNames": ["navbar_link"],
                     "settings": {"link": {"href": "/blog"}}},
                    {"id": {"component": "home", "element": "l2"}, "type": "Link", "styleNames": ["button", "is-lime"],
                     "settings": {"link": {"href": "https://cal.com/seo-scale/30min"}}}]})
            if q.get("type") == "Heading":
                return _json.dumps({"matches": [{"id": {"component": "pg1", "element": "h"}, "type": "Heading",
                                                 "styleNames": ["heading-style-h2"], "headingLevel": 2}]})
            items = [{"id": {"component": "pg1", "element": "p1"}, "type": "Paragraph", "styleNames": ["text-body"],
                      "children": [{"type": "String", "textContent": phrase}]}]
            if st["inserted"]:
                import re as _re
                txt = html.unescape(_re.sub(r"<[^>]+>", " ", st["html"][-1]))
                items.append({"id": {"component": "pg1", "element": "p2"}, "type": "Paragraph",
                              "children": [{"type": "String", "textContent": txt}]})
            return _json.dumps({"matches": items})
        if "build_label" in a:
            st["html"].append(a["html"])
            st["inserted"] = True
        return "{}"
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "call", fake_call)
    monkeypatch.setattr(webflow_mcp.WebflowMCP, "connected", property(lambda self: True))
    client = TestClient(create_app(settings, db, context_factory=factory))
    url = SITE + "blog/referencement-avocat"
    cta = page_insert.propose(factory(), url, "cta")
    sec = page_insert.propose(factory(), url, "section")
    assert cta and sec and page_insert.propose(factory(), url, "cta") is None  # pas de doublon
    assert db.get_proposal(cta)["payload"]["titre"] == "" and db.get_proposal(sec)["payload"]["bouton"] == ""
    assert db.get_proposal(cta)["compliance"]  # relu par le Legal Reviewer
    page = client.get(f"/p/{cta}", auth=("damien", "pw")).text
    assert 'name="bouton_edit"' in page
    client.post(f"/p/{cta}/decision", data={"verdict": "approve", "bouton_edit": "Réserver un appel",
                                            "accroche_edit": "On en parle 30 minutes ?"}, auth=("damien", "pw"))
    for _ in range(60):
        if db.get_proposal(cta)["status"] == "applied":
            break
        _time.sleep(0.05)
    assert db.get_proposal(cta)["payload"]["modifie_par_damien"]["bouton"]["damien"] == "Réserver un appel"
    h = st["html"][0]
    assert 'class="button is-lime"' in h and "utm_content=blog/referencement-avocat" in h and "Réserver un appel" in h
    assert '<p class="text-body">On en parle 30 minutes ?</p>' in h
    assert db.get_proposal(cta)["status"] == "applied"
    page = client.get(f"/p/{sec}", auth=("damien", "pw")).text
    assert 'name="paragraphes_edit"' in page
    client.post(f"/p/{sec}/decision", data={"verdict": "approve", "titre_edit": "Combien de temps ?",
                                            "paragraphes_edit": "Comptez trois à six mois pour les premières demandes "
                                                                "qualifiées.\n\nUn second paragraphe."},
                auth=("damien", "pw"))
    for _ in range(60):
        if db.get_proposal(sec)["status"] == "applied":
            break
        _time.sleep(0.05)
    h = st["html"][1]
    assert '<h2 class="heading-style-h2">Combien de temps ?</h2>' in h and h.count('<p class="text-body">') == 2
    assert db.get_proposal(sec)["status"] == "applied"
    assert client.post("/technique/ajout/sans_cta", auth=("damien", "pw"), follow_redirects=False).status_code == 303


def test_resize_heavy_webp_and_replace_on_pages(env, monkeypatch):
    import io
    import json as _json
    import os

    import httpx
    from PIL import Image

    from seo_platform.agents import image_compress
    from seo_platform.sources import webflow_mcp

    settings, db, llm, factory = env
    big = io.BytesIO()
    Image.frombytes("RGB", (3000, 2000), os.urandom(3000 * 2000 * 3)).save(big, "WEBP", quality=95)
    src = "https://cdn.prod.website-files.com/67703de676cc0636f9d582ca/677c590cda246e22705b5cd7_profil.webp"
    snap = {"issues": [{"code": "image_lourde", "url": SITE, "gravite": "important", "detail": "x",
                        "images": [{"src": src, "ko": len(big.getvalue()) // 1000, "type": "image/webp"}]}]}
    uploads, calls = [], []

    def handler(req: httpx.Request):
        if req.method == "GET" and str(req.url) == src:
            return httpx.Response(200, content=big.getvalue())
        if req.method == "POST" and "s3" in str(req.url):
            uploads.append(req.content)
            return httpx.Response(201)
        return httpx.Response(404)
    http = httpx.Client(transport=httpx.MockTransport(handler))

    class FakeMCP:
        def call(self, name, args):
            a = args["actions"][0]
            calls.append(a)
            if "get_asset" in a:
                return _json.dumps({"result": {"id": "677c590cda246e22705b5cd7", "altText": "Damien Gendron"}})
            if "create_asset" in a:
                return _json.dumps({"result": {"id": "newasset000000000000000a", "uploadUrl": "https://s3.example/up",
                                               "uploadDetails": {"key": "k", "policy": "p"}}})
            if "list_pages" in a:
                return _json.dumps({"pages": [{"id": "home", "publishedPath": "/"}]})
            if "query_elements" in a:
                return _json.dumps({"matches": [
                    {"id": {"component": "home", "element": "i1"}, "type": "Image",
                     "settings": {"assetId": "677c590cda246e22705b5cd7"}},
                    {"id": {"component": "home", "element": "i2"}, "type": "Image", "settings": {"assetId": "autre"}}]})
            return "{}"
    rep = image_compress.resize_and_replace(db, FakeMCP(), http, "67703de676cc0636f9d582ca", snap)
    line = rep["images"][0]
    assert line["remplacees"] == 1 and line["largeur"] == 1600 and line["apres_ko"] < line["avant_ko"], line
    assert uploads and b"policy" in uploads[0]
    sets = [a["set_image_asset"] for a in calls if "set_image_asset" in a]
    assert sets == [{"id": {"component": "home", "element": "i1"}, "image_asset_id": "newasset000000000000000a"}]
    assert any(a.get("update_asset", {}).get("alt_text") == "Damien Gendron" for a in calls)
    assert not any("delete_asset" in a for a in calls)  # l'original reste dans la médiathèque
    assert any(i["id"] == "redimension" for i in publisher.pending_publish(db))


def test_conversion_text_replaced_without_ai():
    import json as _json

    from seo_platform.agents import link_inserter

    calls = []

    class M:
        def call(self, name, args):
            a = args["actions"][0]
            calls.append(a)
            if "list_pages" in a:
                return _json.dumps({"pages": [{"id": "home", "publishedPath": "/"}]})
            if "query_elements" in a:
                return _json.dumps({"matches": [
                    {"id": {"component": "home", "element": "wrap"}, "type": "Block",
                     "children": [{"type": "Paragraph"}]},
                    {"id": {"component": "home", "element": "btn"}, "type": "Link", "textContent": "Prendre rendez-vous",
                     "children": [{"type": "String", "textContent": "Prendre rendez-vous"}]}]})
            return "{}"

    class Ctx:
        webflow_mcp = M()

        class settings:
            webflow_site_id = "s"
    p = {"payload": {"url": SITE, "texte_actuel": "Prendre rendez-vous", "texte_nouveau": "Réserver l'analyse offerte"}}
    res = link_inserter.replace_text(Ctx, p)
    assert res["fait"] and calls[-1]["set_text"] == {"id": {"component": "home", "element": "btn"},
                                                     "text": "Réserver l'analyse offerte"}
    p["payload"]["texte_actuel"] = "Absent de la page"
    calls.clear()
    M.call = lambda self, n, a: _json.dumps({"pages": [{"id": "home", "publishedPath": "/"}]}) \
        if "list_pages" in a["actions"][0] else _json.dumps({"matches": []})
    assert link_inserter.replace_text(Ctx, p) is None  # l'agent IA prend le relais


def test_manual_settings_get_exact_values():
    from seo_platform.agents import webflow_agent

    snap = {"pages": {SITE: {"status": 200, "title": "Accueil SEO avocat", "noindex": False, "profondeur": 0},
                      SITE + "blog/seo-local": {"status": 200, "title": "SEO local avocat", "noindex": False,
                                                 "profondeur": 1}}, "issues": []}
    ms = webflow_agent.manual_steps(snap, "erreur_http", [{"url": SITE + "blog/seo-local-ancien", "detail": "statut 404"}])
    assert ms["lignes"] == [("/blog/seo-local-ancien", "/blog/seo-local")] and "publishing" in ms["lien"]
    ms = webflow_agent.manual_steps(snap, "slash_duplique", [{"url": SITE + "contact/", "detail": ""}])
    assert ms["lignes"] == [("/contact/", "/contact")]
    assert webflow_agent.manual_steps(snap, "lente", []) is None


def test_conversion_and_title_edits_and_booking_link_tagging(env, monkeypatch):
    import json as _json

    from seo_platform.agents import link_inserter

    settings, db, llm, factory = env
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    conv = db.add_proposal(agent="conversion", kind="conversion_test", run_id=None, dedup_key="t1", title="Test",
                           summary="", payload={"url": SITE, "texte_actuel": "Prendre rendez-vous",
                                                "texte_nouveau": "Réserver", "emplacement": "bouton", "minutes": 2,
                                                "impact": 3, "confiance": 3, "hypothese": "h",
                                                "indicateur": "clic_reserver", "effet_attendu": "+"})
    assert 'name="texte_nouveau_edit"' in client.get(f"/p/{conv}", auth=("damien", "pw")).text
    r = client.post(f"/p/{conv}/decision", data={"verdict": "approve",
                                                 "texte_nouveau_edit": "Dernière chance pour réserver !"},
                    auth=("damien", "pw"))
    assert r.status_code == 400 and "urgence" in r.text and db.get_proposal(conv)["status"] == "pending"
    client.post(f"/p/{conv}/decision", data={"verdict": "approve", "texte_nouveau_edit": "Réserver l'analyse offerte"},
                auth=("damien", "pw"))
    p = db.get_proposal(conv)
    assert p["payload"]["texte_nouveau"] == "Réserver l'analyse offerte" and p["status"] != "pending"
    meta = db.add_proposal(agent="technical_seo", kind="meta_update", run_id=None, dedup_key="m1", title="Meta",
                           summary="", payload={"url": SITE, "path": "/", "title": "Ancien choix IA",
                                                "meta_description": "Meta IA", "variantes": [], "choix": 0})
    assert 'name="title_edit"' in client.get(f"/p/{meta}", auth=("damien", "pw")).text
    client.post(f"/p/{meta}/decision", data={"verdict": "approve", "title_edit": "Agence SEO pour avocats"},
                auth=("damien", "pw"))
    p = db.get_proposal(meta)
    assert p["payload"]["title"] == "Agence SEO pour avocats" and p["payload"]["meta_description"] == "Meta IA"
    assert p["payload"]["modifie_par_damien"]["title"]["ia"] == "Ancien choix IA"

    calls = []

    class M:
        def call(self, name, args):
            a = args["actions"][0]
            calls.append(a)
            if "list_pages" in a:
                return _json.dumps({"pages": [{"id": "home", "publishedPath": "/"}]})
            if "query_elements" in a:
                return _json.dumps({"matches": [{"id": {"component": "home", "element": "b1"}, "type": "Link",
                                                 "settings": {"link": {"href": "https://cal.com/seo-scale/30min"}}}]})
            return "{}"
    ctx = factory()
    ctx.webflow_mcp = M()
    rep = link_inserter.tag_booking_links(ctx, [{"url": SITE, "a_marquer": [
        {"actuel": "https://cal.com/seo-scale/30min",
         "nouveau": "https://cal.com/seo-scale/30min?utm_source=site&utm_content=accueil"},
        {"actuel": "https://cal.com/autre", "nouveau": "x"}]}])
    assert rep["pages"][0]["marques"] == 1 and rep["pages"][0]["restants"] == ["https://cal.com/autre"]
    assert calls[-1]["set_link"]["link"].endswith("utm_content=accueil")
    assert any(i["id"] == "utm" for i in publisher.pending_publish(db))
    assert client.get("/conversion", auth=("damien", "pw")).status_code == 200


def test_director_and_other_cards_editable_and_owner_action_by_agent(env, monkeypatch):
    from seo_platform import edits
    from seo_platform.agents import webflow_agent
    from seo_platform.sources import webflow_mcp

    settings, db, llm, factory = env
    run_once(factory())
    client = TestClient(create_app(settings, db, context_factory=factory))
    A = ("damien", "pw")
    for k in ("strategy_update", "google_rules", "owner_action", "authority_outreach"):
        for p in db.list_proposals(kind=k, limit=50):
            db.set_status(p["id"], "superseded")

    plan = db.add_proposal(agent="seo_director", kind="strategy_update", run_id=None, dedup_key="plan-x",
                           title="Plan", summary="", payload={"plan": "Plan IA", "justification": "j"})
    assert 'name="plan_edit"' in client.get(f"/p/{plan}", auth=A).text
    client.post(f"/p/{plan}/decision", data={"verdict": "approve", "plan_edit": "Mon plan à moi"}, auth=A)
    assert db.get_kv("seo_plan") == "Mon plan à moi"
    assert edits.recent_for(db, "seo_director")[-1]["damien"] == "Mon plan à moi"
    assert "Mon plan à moi" in factory().system_prompt("seo_director")

    brief = [p for p in db.list_proposals(kind="content_brief", limit=20)][0]
    db.set_status(brief["id"], "pending")
    assert 'name="angle_edit"' in client.get(f"/p/{brief['id']}", auth=A).text
    client.post(f"/p/{brief['id']}/decision", data={"verdict": "approve", "angle_edit": "Angle de Damien",
                                                    "plan_edit": "- Partie A\n- Partie B"}, auth=A)
    d = db.get_proposal(brief["id"])["payload"]
    assert d["angle"] == "Angle de Damien" and d["plan"] == ["Partie A", "Partie B"]

    rules = db.add_proposal(agent="seo_director", kind="google_rules", run_id=None, dedup_key="g-x", title="Règles",
                            summary="", payload={"annonce": "a", "lien": "https://x", "date": "2026-12-01",
                                                 "regles": [{"regle": "Règle un", "famille": "F"},
                                                            {"regle": "Règle deux", "famille": "F"}]})
    assert 'name="regle_0"' in client.get(f"/p/{rules}", auth=A).text
    client.post(f"/p/{rules}/decision", data={"verdict": "approve", "regles_revue": "1", "garder": ["0"],
                                              "regle_0": "Règle un corrigée", "raison_1": "hors sujet"}, auth=A)
    d = db.get_proposal(rules)["payload"]
    assert [r["regle"] for r in d["regles"]] == ["Règle un corrigée"] and d["ecartees"][0]["raison"] == "hors sujet"

    out = db.add_proposal(agent="authority", kind="authority_outreach", run_id=None, dedup_key="a-x", title="Contact",
                          summary="", payload={"type": "avis_client", "minutes": 5, "regles": "r", "objet": "Objet",
                                               "message": "Bonjour"})
    r = client.post(f"/p/{out}/decision", data={"verdict": "approve", "message_edit": "Je vous propose une contrepartie"},
                    auth=A)
    assert r.status_code == 400 and db.get_proposal(out)["status"] == "pending"
    client.post(f"/p/{out}/decision", data={"verdict": "approve", "message_edit": "Bonjour, merci !"}, auth=A)
    assert db.get_proposal(out)["payload"]["message"] == "Bonjour, merci !"

    monkeypatch.setattr(webflow_mcp.WebflowMCP, "connected", property(lambda self: True))
    launched = []
    monkeypatch.setattr(webflow_agent, "apply_in_background", lambda f, pid: launched.append(pid) or True)
    act = db.add_proposal(agent="seo_director", kind="owner_action", run_id=None, dedup_key="o-x", title="Action",
                          summary="", payload={"url": SITE, "etapes": "Changer le H2", "minutes_action": 5})
    assert "Valider et le faire faire par l&#39;agent Webflow" in client.get(f"/p/{act}", auth=A).text \
        or "Valider et le faire faire par l'agent Webflow" in client.get(f"/p/{act}", auth=A).text
    client.post(f"/p/{act}/valider-agent", data={"etapes_edit": "Changer le H2 en « Nos résultats »"}, auth=A)
    p = db.get_proposal(act)
    assert p["status"] == "approved" and launched == [act] and "Nos résultats" in p["payload"]["etapes"]
    assert any("Nos résultats" in line for line in publisher.card_brief(p))

    art = db.add_proposal(agent="content_writer", kind="article_draft", run_id=None, dedup_key="art-x", title="Art",
                          summary="", payload={"titre_h1": "H1 IA", "chapo": "c", "meta_title": "T IA",
                                               "meta_description": "M", "corps_html": "<p>x</p>", "slug": "s",
                                               "mot_cle_principal": "k",
                                               "pret_a_coller": {"corps_html": "<p>x</p>", "head_code": "",
                                                                 "reglages": {"slug": "s", "title": "T IA",
                                                                              "meta_description": "M", "og_title": "T IA"}}})
    assert 'name="meta_title_edit"' in client.get(f"/p/{art}", auth=A).text
    client.post(f"/p/{art}/decision", data={"verdict": "approve", "meta_title_edit": "Title de Damien"}, auth=A)
    d = db.get_proposal(art)["payload"]
    assert d["meta_title"] == "Title de Damien" and d["pret_a_coller"]["reglages"]["title"] == "Title de Damien"


def test_editorial_cadence_and_plan_revised_at_once(env):
    import time

    from seo_platform.agents import content_strategist, seo_director
    from seo_platform.profile import get_profile, save_profile

    settings, db, llm, factory = env
    ctx = factory()
    save_profile(db, get_profile(db) | {"articles_par_semaine": 2})
    done = content_strategist.keep_pipeline(ctx)
    briefs = db.list_proposals(kind="content_brief", limit=10)
    assert done and briefs and briefs[0]["payload"]["mission"]["auto"]
    assert "2 nouveaux articles par semaine" in [p for n, p in llm.calls if n.startswith("run_agent:")][-1]
    assert content_strategist.keep_pipeline(ctx) == []  # un brief automatique par jour au plus
    save_profile(db, get_profile(db) | {"articles_par_semaine": 0})
    ctx.today = ctx.today.fromordinal(ctx.today.toordinal() + 1)
    assert content_strategist.keep_pipeline(ctx) == []

    save_profile(db, get_profile(db) | {"articles_par_semaine": 2})
    pid = db.add_proposal(agent="seo_director", kind="strategy_update", run_id=None, dedup_key="plan",
                          title="Plan SEO trimestriel : proposition", summary="", payload={"plan": "# Plan lent"})
    client = TestClient(create_app(settings, db, context_factory=factory))
    r = client.post(f"/p/{pid}/decision", data={"verdict": "revise", "comment": "2 articles/semaine, accélère"},
                    auth=("damien", "pw"), follow_redirects=False)
    assert r.headers["location"] == f"/p/{pid}"
    for _ in range(50):
        new = db.list_proposals(status="pending", kind="strategy_update")
        if new:
            break
        time.sleep(0.05)
    assert new and new[0]["parent_id"] == pid and db.get_proposal(pid)["status"] == "superseded"
    assert "accélère" in [p for n, p in llm.calls if n == "PlanRevision"][-1]
    html = client.get(f"/p/{new[0]['id']}", auth=("damien", "pw")).text
    assert "Ce qui change suite à ton retour" in html and "Contre-vérification" in html
    cv = new[0]["payload"]["contre_verification"]
    assert cv["refait"] and cv["problemes_initiaux"] and cv["restants"] == []
    slow = ("## Feuille de route\n- Décembre : corriger les annonces\n- Janvier : décision au 07/01 selon l'évolution\n"
            "- Février : contenu citable seulement si la collecte est fiable\n- Mars : bilan")
    pb = seo_director.plan_problems(slow, get_profile(db) | {"articles_par_semaine": 2})
    assert any("2 nouveaux articles" in p for p in pb) and any("repoussent" in p for p in pb)
    assert len(pb) == 2  # la structure et les priorités restent le choix du Director
    assert client.get("/plan-courant", auth=("damien", "pw"), follow_redirects=False).headers["location"] == \
        f"/p/{new[0]['id']}"
    assert "articles_par_semaine" in client.get("/agence", auth=("damien", "pw")).text


def test_budget_cap_alert_lists_blocked_missions(env, monkeypatch):
    from datetime import date as d

    from seo_platform import costs
    from seo_platform.agents import seo_director, technical_seo

    settings, db, llm, factory = env
    ctx = factory()
    ctx.today = d(2026, 12, 20)
    assert costs.DEFAULT_MAX_RUN == 0  # seule limite : le plafond du mois

    def blocked(*a, **k):
        raise RuntimeError("Appel Claude non lancé : plafond du mois atteint (50.10 $ / 50.00 $).")
    monkeypatch.setattr(technical_seo, "mission_meta", blocked)
    missions = [{"type": "meta", "titre": "Title de l'accueil", "cible": SITE, "score_priorite": 9},
                {"type": "action", "titre": "Demander un avis", "consigne": "x", "score_priorite": 5}]
    created = seo_director.execute_missions(ctx, missions, None)
    assert len(created) == 1  # la mission suivante tourne quand même
    costs.note_blocked("Content Writer")
    with db.tx() as c:
        c.executescript(costs.SCHEMA)
        c.execute("INSERT INTO api_costs (day, run_id, provider, model, usage, calls, input_tokens, output_tokens, "
                  "searches, usd) VALUES ('2026-12-05', 1, 'anthropic', 'claude-opus-5-5', 'x', 1, 0, 0, 0, 50.1)")
    a = costs.save_blocked(db, ctx.today)
    assert a["nb_missions"] == 1 and a["nb_taches"] == 1 and a["estimation_bloque_usd"] == 1.8
    assert a["jours_restants"] == 11 and a["estimation_fin_de_mois_usd"] > a["estimation_bloque_usd"]
    assert a["plafond_conseille_usd"] % 10 == 0 and a["plafond_conseille_usd"] > 50
    monkeypatch.setattr(costs, "date", type("D", (), {"today": staticmethod(lambda: d(2026, 12, 20))}))
    client = TestClient(create_app(settings, db, context_factory=factory))
    html = client.get("/", auth=("damien", "pw")).text
    assert "Plafond Claude du mois atteint" in html and "Title de l&#39;accueil" in html
    assert "ANTHROPIC_MAX_USD_PER_MONTH" in html
    assert costs.save_blocked(db, ctx.today) is None  # passage sans blocage (plafond relevé) : l'alerte disparaît
    assert "Plafond Claude du mois atteint" not in client.get("/", auth=("damien", "pw")).text

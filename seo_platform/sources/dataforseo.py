"""DataForSEO : volumes de recherche Google (France, français).

Facturé à l'appel (environ 0,09 $ en direct, jusqu'à 1 000 mots-clés par appel) : on regroupe les mots-clés,
on garde les résultats 30 jours en cache et on plafonne le nombre d'appels par mois (voir keywords.py).
"""
from __future__ import annotations

API = "https://api.dataforseo.com/v3/keywords_data/google_ads/search_volume/live"
FRANCE, FRENCH = 2250, "fr"
PRICE_PER_CALL = 0.09


class DataForSEO:
    def __init__(self, login: str, password: str):
        self.auth = (login, password)

    def search_volume(self, keywords: list[str]) -> dict[str, dict]:
        import httpx

        body = [{"keywords": keywords[:1000], "location_code": FRANCE, "language_code": FRENCH}]
        r = httpx.post(API, json=body, auth=self.auth, timeout=90)
        r.raise_for_status()
        data = r.json()
        task = (data.get("tasks") or [{}])[0]
        if task.get("status_code") not in (20000, None):
            raise RuntimeError(f"DataForSEO : {task.get('status_message')}")
        out = {}
        for row in task.get("result") or []:
            months = sorted(row.get("monthly_searches") or [], key=lambda m: (m["year"], m["month"]))
            out[row["keyword"]] = {
                "volume": row.get("search_volume"),
                "cpc_usd": row.get("cpc"),
                "concurrence_ads": row.get("competition"),
                "12_mois": [m.get("search_volume") for m in months[-12:]],
            }
        return out

    def serp(self, keyword: str, depth: int = 10) -> dict:
        """Page de résultats Google France (bureau) : classement, annonces, « Autres questions », réponse IA.

        Environ 0,002 $ la première page de 10 résultats, 0,0015 $ chaque page suivante (depth=30 : 0,005 $),
        + 0,002 $ si une réponse IA est chargée (remboursé sinon) + 0,00015 $ par question dépliée.
        """
        import httpx

        body = [{"keyword": keyword, "location_code": FRANCE, "language_code": FRENCH, "device": "desktop",
                 "depth": max(10, min(100, depth)), "load_async_ai_overview": True, "people_also_ask_click_depth": 1,
                 "resolve_poisoned_results": False}]
        r = httpx.post(SERP_API, json=body, auth=self.auth, timeout=120)
        r.raise_for_status()
        task = (r.json().get("tasks") or [{}])[0]
        if task.get("status_code") not in (20000, None):
            raise RuntimeError(f"DataForSEO : {task.get('status_message')}")
        result = (task.get("result") or [{}])[0] or {}
        return parse_serp(result, depth)


SERP_API = "https://api.dataforseo.com/v3/serp/google/organic/live/advanced"


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def parse_serp(result: dict, depth: int = 10) -> dict:
    """Résumé compact et défensif (la structure exacte des blocs varie selon les fonctionnalités affichées).

    « resultats » = top 10 (lu par les briefs) ; « resultats_suite » = positions 11 à depth (suivi des positions) ;
    « annonces » = annonces Google Ads de la page (déjà payée, sans surcoût)."""
    items = result.get("items") or []
    organic = [{"position": it.get("rank_group"), "domaine": it.get("domain"), "url": it.get("url"),
                "titre": it.get("title"), "extrait": (it.get("description") or "")[:200]}
               for it in items if it.get("type") == "organic"][:max(10, depth)]
    ads = [{"position": it.get("rank_group"), "domaine": it.get("domain"), "url": it.get("url"),
            "titre": it.get("title"), "extrait": (it.get("description") or "")[:200]}
           for it in items if it.get("type") == "paid"][:8]
    questions = []
    for it in items:
        if it.get("type") == "people_also_ask":
            for el in it.get("items") or []:
                if el.get("title") and el["title"] not in questions:
                    questions.append(el["title"])
    ai = next((it for it in items if "ai_overview" in str(it.get("type", ""))), None)
    ai_out = None
    if ai:
        refs = [n for n in _walk(ai) if isinstance(n, dict) and n.get("url") and n.get("domain")]
        text = " ".join(n.get("text") or "" for n in (ai.get("items") or []) if isinstance(n, dict))
        ai_out = {"sources_citees": list(dict.fromkeys(n["domain"] for n in refs))[:12],
                  "texte": text[:1200]}
    return {"requete": result.get("keyword"), "types_de_blocs": result.get("item_types") or [],
            "resultats": organic[:10], "resultats_suite": [{k: r[k] for k in ("position", "domaine", "url", "titre")}
                                                          for r in organic[10:]],
            "annonces": ads, "autres_questions": questions[:8], "reponse_ia_google": ai_out}

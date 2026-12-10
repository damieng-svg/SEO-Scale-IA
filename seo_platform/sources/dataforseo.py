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

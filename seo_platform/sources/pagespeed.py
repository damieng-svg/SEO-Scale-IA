"""PageSpeed Insights (gratuit) : Core Web Vitals réels (Chrome UX Report) et mesure de laboratoire, sur mobile.

Une clé (PAGESPEED_API_KEY) est facultative : sans clé, le quota est faible mais suffit pour 5 pages par semaine.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

API = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
FIELD_METRICS = {
    "LARGEST_CONTENTFUL_PAINT_MS": "LCP (ms)",
    "INTERACTION_TO_NEXT_PAINT": "INP (ms)",
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": "CLS (x100)",
}
CATEGORY = {"FAST": "bon", "AVERAGE": "à améliorer", "SLOW": "mauvais", "NONE": None}


def parse(url: str, data: dict) -> dict:
    lh = data.get("lighthouseResult", {})
    audits = lh.get("audits", {})
    perf = lh.get("categories", {}).get("performance", {}).get("score")

    def field(exp: dict) -> dict | None:
        metrics = exp.get("metrics") or {}
        if not metrics:
            return None
        return {
            "global": CATEGORY.get(exp.get("overall_category", "NONE")),
            **{label: {"valeur": metrics[k].get("percentile"), "verdict": CATEGORY.get(metrics[k].get("category"))}
               for k, label in FIELD_METRICS.items() if k in metrics},
        }

    opportunities = sorted(
        ({"titre": a.get("title"), "gain_ms": round((a.get("details") or {}).get("overallSavingsMs") or 0)}
         for a in audits.values() if (a.get("details") or {}).get("type") == "opportunity"
         and ((a.get("details") or {}).get("overallSavingsMs") or 0) >= 200),
        key=lambda x: -x["gain_ms"])[:4]
    third = [{"service": (i.get("entity") if isinstance(i.get("entity"), str) else (i.get("entity") or {}).get("text", "?")),
              "blocage_ms": round(i.get("blockingTime") or 0)}
             for i in ((audits.get("third-party-summary") or {}).get("details") or {}).get("items", [])
             if (i.get("blockingTime") or 0) >= 100]
    return {
        "url": url,
        "services_tiers_lents": sorted(third, key=lambda x: -x["blocage_ms"])[:4],
        "score_mobile": round(perf * 100) if perf is not None else None,
        "terrain_page": (None if data.get("loadingExperience", {}).get("origin_fallback")
                         else field(data.get("loadingExperience", {}))),
        "terrain_site": field(data.get("originLoadingExperience", {})),
        "labo": {k: audits.get(a, {}).get("displayValue") for k, a in
                 (("LCP", "largest-contentful-paint"), ("CLS", "cumulative-layout-shift"), ("TBT", "total-blocking-time"))},
        "pistes": opportunities,
    }


class PageSpeed:
    def __init__(self, api_key: str = ""):
        self.key = api_key

    def run(self, url: str) -> dict:
        import httpx

        params = {"url": url, "strategy": "mobile", "category": "performance", "locale": "fr"}
        if self.key:
            params["key"] = self.key
        r = httpx.get(API, params=params, timeout=120)
        r.raise_for_status()
        return parse(url, r.json())

    def screenshots(self, url: str) -> dict:
        """Captures mobiles de Lighthouse : premier écran et page entière (data URL base64)."""
        import httpx

        params = {"url": url, "strategy": "mobile", "category": "performance", "locale": "fr"}
        if self.key:
            params["key"] = self.key
        r = httpx.get(API, params=params, timeout=120)
        r.raise_for_status()
        lh = r.json().get("lighthouseResult", {})
        first = ((lh.get("audits", {}).get("final-screenshot") or {}).get("details") or {}).get("data")
        full = ((lh.get("fullPageScreenshot") or (lh.get("audits", {}).get("full-page-screenshot") or {}).get("details")
                 or {}).get("screenshot") or {}).get("data")
        return {"premier_ecran": first, "page_entiere": full}

    def run_many(self, urls: list[str]) -> list[dict]:
        def one(u):
            try:
                return self.run(u)
            except Exception as exc:  # une page en erreur n'arrête pas les autres
                return {"url": u, "erreur": str(exc)[:200]}

        with ThreadPoolExecutor(max_workers=3) as pool:
            return list(pool.map(one, urls))

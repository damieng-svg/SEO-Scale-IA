"""Google Search Console via un compte de service.

Le compte de service (adresse en ...@...iam.gserviceaccount.com) doit être ajouté
comme utilisateur de la propriété dans Search Console (droits « Restreint » suffisent).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
GSC_LAG_DAYS = 3  # les données Search Console arrivent avec ~2-3 jours de retard


@dataclass
class Row:
    keys: list[str]
    clicks: float
    impressions: float
    ctr: float
    position: float


class SearchConsole(Protocol):
    def query(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000,
              filters: dict[str, str] | None = None) -> list[Row]: ...


def period(days: int, offset_days: int = 0, today: date | None = None) -> tuple[date, date]:
    """Fenêtre de `days` jours se terminant au dernier jour disponible (moins offset)."""
    end = (today or date.today()) - timedelta(days=GSC_LAG_DAYS + offset_days)
    return end - timedelta(days=days - 1), end


class GoogleSearchConsole:
    def __init__(self, site_url: str, credentials_json: str = "", credentials_file: str = ""):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        if credentials_json:
            info = json.loads(credentials_json)
            creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
        else:
            creds = service_account.Credentials.from_service_account_file(credentials_file, scopes=SCOPES)
        self.service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)
        self.site_url = site_url

    def query(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000,
              filters: dict[str, str] | None = None) -> list[Row]:
        """filters : {"query": "texte contenu", "page": "texte contenu"} (opérateur « contains »)."""
        rows: list[Row] = []
        start_row = 0
        while True:
            body = {
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
                "dimensions": dimensions,
                "rowLimit": min(row_limit - len(rows), 25000),
                "startRow": start_row,
            }
            if filters:
                body["dimensionFilterGroups"] = [{"filters": [
                    {"dimension": dim, "operator": "contains", "expression": expr}
                    for dim, expr in filters.items() if expr
                ]}]
            resp = self.service.searchanalytics().query(siteUrl=self.site_url, body=body).execute()
            batch = resp.get("rows", [])
            rows += [
                Row(r.get("keys", []), r["clicks"], r["impressions"], r["ctr"], r["position"])
                for r in batch
            ]
            if not batch or len(rows) >= row_limit or len(batch) < body["rowLimit"]:
                return rows
            start_row += len(batch)


    def query_ai(self, start: date, end: date, dimensions: list[str], row_limit: int = 1000) -> list[Row]:
        """Performance dans les fonctionnalités d'IA générative de Google (AI Overviews, mode IA).

        Même méthode searchanalytics.query avec scope=generativeAi. Pas de requêtes ni de position :
        dimensions page, country, device ou date uniquement. Données disponibles depuis le 18/05/2026.
        """
        body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": dimensions,
                "rowLimit": min(row_limit, 25000), "type": "web", "scope": "generativeAi"}
        resp = self.service.searchanalytics().query(siteUrl=self.site_url, body=body).execute()
        return [Row(r.get("keys", []), r["clicks"], r["impressions"], r["ctr"], 0.0) for r in resp.get("rows", [])]


def google_ai_summary(gsc, today: date | None = None, days: int = 28) -> dict:
    """Part de nos impressions et clics Google qui viennent des réponses IA (AI Overviews, mode IA),
    sur 28 jours comparés aux 28 précédents, et les pages les plus montrées dans ces réponses."""
    if not hasattr(gsc, "query_ai"):
        return {"disponible": False}

    def totals(rows):
        clicks, imp = sum(r.clicks for r in rows), sum(r.impressions for r in rows)
        return {"clics": round(clicks), "impressions": round(imp), "ctr_pct": round(100 * clicks / imp, 2) if imp else 0.0}

    out: dict = {"disponible": True, "fenetre_jours": days}
    for label, offset in (("periode", 0), ("periode_precedente", days)):
        start, end = period(days, offset, today)
        ai, overall = totals(gsc.query_ai(start, end, ["date"])), totals(gsc.query(start, end, ["date"], 400))
        out[label] = {
            "du": start.isoformat(), "au": end.isoformat(), "ia_google": ai, "total_google": overall,
            "part_ia_impressions_pct": round(100 * ai["impressions"] / overall["impressions"], 1) if overall["impressions"] else 0.0,
            "part_ia_clics_pct": round(100 * ai["clics"] / overall["clics"], 1) if overall["clics"] else 0.0,
        }
    start, end = period(days, 0, today)
    pages_all = {r.keys[0]: r for r in gsc.query(start, end, ["page"], 500)}
    pages = sorted(gsc.query_ai(start, end, ["page"], 200), key=lambda r: -r.impressions)[:10]
    out["pages_dans_les_reponses_ia"] = [{
        "page": r.keys[0], "impressions_ia": round(r.impressions), "clics_ia": round(r.clicks),
        "part_ia_de_la_page_pct": round(100 * r.impressions / pages_all[r.keys[0]].impressions, 1)
        if r.keys[0] in pages_all and pages_all[r.keys[0]].impressions else None,
    } for r in pages]
    out["note"] = ("Données Google sans requêtes ni position. Un CTR plus faible dans les réponses IA est normal : "
                   "l'enjeu est d'y être cité et de rester la source choisie.")
    return out


def inspect_urls(gsc, site_url: str, urls: list[str]) -> list[dict]:
    """Inspection d'URL (index Google) : statut d'indexation, canonique, dernière exploration."""
    service = getattr(gsc, "service", None)
    if service is None:
        return []
    out = []
    for url in urls:
        try:
            res = service.urlInspection().index().inspect(
                body={"inspectionUrl": url, "siteUrl": site_url, "languageCode": "fr-FR"}).execute()
            idx = res.get("inspectionResult", {}).get("indexStatusResult", {})
            out.append({"url": url, "verdict": idx.get("verdict"), "couverture": idx.get("coverageState"),
                        "indexation": idx.get("indexingState"), "derniere_exploration": idx.get("lastCrawlTime"),
                        "canonique_google": idx.get("googleCanonical"), "canonique_declaree": idx.get("userCanonical")})
        except Exception as exc:  # une URL en erreur n'arrête pas les autres
            out.append({"url": url, "erreur": str(exc)[:200]})
    return out

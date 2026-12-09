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

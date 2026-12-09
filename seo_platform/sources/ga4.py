"""Google Analytics 4 (Data API) : quelles pages amènent des visites et des clics « Réserver »."""
from __future__ import annotations

import json
from datetime import date, timedelta

SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]
KEY_EVENTS = ("reserver_analyse", "contact_whatsapp", "appel_telephone")


class GA4:
    def __init__(self, property_id: str, credentials_json: str = "", credentials_file: str = ""):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        if credentials_json:
            creds = service_account.Credentials.from_service_account_info(json.loads(credentials_json), scopes=SCOPES)
        else:
            creds = service_account.Credentials.from_service_account_file(credentials_file, scopes=SCOPES)
        self.service = build("analyticsdata", "v1beta", credentials=creds, cache_discovery=False)
        self.property = f"properties/{property_id.removeprefix('properties/')}"

    def _report(self, body: dict) -> list[dict]:
        resp = self.service.properties().runReport(property=self.property, body=body).execute()
        dims = [d["name"] for d in resp.get("dimensionHeaders", [])]
        mets = [m["name"] for m in resp.get("metricHeaders", [])]
        return [dict(zip(dims, [v["value"] for v in r.get("dimensionValues", [])]))
                | {m: float(v["value"]) for m, v in zip(mets, r.get("metricValues", []))}
                for r in resp.get("rows", [])]

    def summary(self, today: date) -> dict:
        rng = [{"startDate": (today - timedelta(days=28)).isoformat(), "endDate": today.isoformat()}]
        channels = self._report({"dateRanges": rng, "dimensions": [{"name": "sessionDefaultChannelGroup"}],
                                 "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}]})
        events = self._report({
            "dateRanges": rng,
            "dimensions": [{"name": "eventName"}, {"name": "landingPage"}, {"name": "sessionDefaultChannelGroup"}],
            "metrics": [{"name": "eventCount"}],
            "dimensionFilter": {"filter": {"fieldName": "eventName",
                                           "inListFilter": {"values": list(KEY_EVENTS)}}},
            "limit": 100,
        })
        pages = self._report({
            "dateRanges": rng, "dimensions": [{"name": "landingPage"}],
            "metrics": [{"name": "sessions"}, {"name": "engagementRate"}],
            "dimensionFilter": {"filter": {"fieldName": "sessionDefaultChannelGroup",
                                           "stringFilter": {"value": "Organic Search"}}},
            "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}], "limit": 15,
        })
        return {
            "periode": "28 derniers jours",
            "sessions_par_canal": {c["sessionDefaultChannelGroup"]: int(c["sessions"]) for c in channels},
            "evenements_cles": [{"evenement": e["eventName"], "page_entree": e["landingPage"],
                                 "canal": e["sessionDefaultChannelGroup"], "nombre": int(e["eventCount"])}
                                for e in events],
            "evenements_configures": sorted({e["eventName"] for e in events}),
            "pages_entree_seo": [{"page": p["landingPage"], "sessions": int(p["sessions"]),
                                  "taux_engagement": round(p["engagementRate"], 2)} for p in pages],
        }

"""Bing Webmaster Tools : la recherche de ChatGPT et de Copilot s'appuie en grande partie sur l'index de Bing."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

API = "https://ssl.bing.com/webmaster/api.svc/json/"


def _date(raw: str) -> date | None:
    m = re.search(r"Date\((-?\d+)", raw or "")
    return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date() if m else None


class BingWebmaster:
    def __init__(self, api_key: str, site_url: str):
        self.key, self.site = api_key, site_url

    def _get(self, method: str) -> list[dict]:
        import httpx

        r = httpx.get(API + method, params={"siteUrl": self.site, "apikey": self.key}, timeout=60)
        r.raise_for_status()
        return r.json().get("d") or []

    def submit_urls(self, urls: list[str]) -> int:
        """Demande à Bing d'explorer ces URL (nouvelles pages, pages modifiées). Quota quotidien limité."""
        import httpx

        if not urls:
            return 0
        r = httpx.post(API + "SubmitUrlBatch", params={"apikey": self.key},
                       json={"siteUrl": self.site, "urlList": urls}, timeout=60)
        r.raise_for_status()
        return len(urls)

    def _get_raw(self, method: str, **params) -> dict | list:
        import httpx

        r = httpx.get(API + method, params={"siteUrl": self.site, "apikey": self.key, **params}, timeout=60)
        r.raise_for_status()
        return r.json().get("d") or {}

    def linking_domains(self, max_pages: int = 10) -> dict[str, list[dict]]:
        """Sites qui pointent vers nous (liens entrants vus par Bing) : domaine -> [{source, cible, ancre}]."""
        from urllib.parse import urlparse

        counts = self._get_raw("GetLinkCounts", page=0)
        pages = [x.get("Url") for x in (counts.get("Links") if isinstance(counts, dict) else counts) or []
                 if x.get("Url")][:max_pages]
        out: dict[str, list[dict]] = {}
        for target in pages:
            got = self._get_raw("GetUrlLinks", link=target, page=0)
            for det in (got.get("Details") if isinstance(got, dict) else got) or []:
                src = det.get("Url") or ""
                host = urlparse(src).netloc.lower().removeprefix("www.")
                if host:
                    out.setdefault(host, []).append({"source": src, "cible": target, "ancre": det.get("AnchorText", "")})
        return out

    def summary(self, today: date) -> dict:
        """28 derniers jours contre les 28 précédents, et requêtes principales."""
        traffic = [(d, row) for row in self._get("GetRankAndTrafficStats") if (d := _date(row.get("Date")))]
        cur_start, prev_start = today - timedelta(days=28), today - timedelta(days=56)

        def tot(rows):
            return {"clics": sum(r.get("Clicks", 0) for _, r in rows),
                    "impressions": sum(r.get("Impressions", 0) for _, r in rows)}

        queries = [(d, row) for row in self._get("GetQueryStats") if (d := _date(row.get("Date")))]
        recent = [r for d, r in queries if d >= cur_start]
        agg: dict[str, dict] = {}
        for r in recent:
            a = agg.setdefault(r.get("Query", ""), {"requete": r.get("Query", ""), "clics": 0, "impressions": 0, "pos_w": 0.0})
            a["clics"] += r.get("Clicks", 0)
            a["impressions"] += r.get("Impressions", 0)
            a["pos_w"] += r.get("AvgImpressionPosition", 0) * r.get("Impressions", 0)
        top = sorted(agg.values(), key=lambda a: -a["impressions"])[:15]
        for a in top:
            a["position"] = round(a.pop("pos_w") / a["impressions"], 1) if a["impressions"] else None
        return {
            "28_jours": tot([x for x in traffic if x[0] >= cur_start]),
            "28_jours_precedents": tot([x for x in traffic if prev_start <= x[0] < cur_start]),
            "requetes": top,
        }

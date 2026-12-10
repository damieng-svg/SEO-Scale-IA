"""Microsoft Clarity (Data Export API) : ce que les visiteurs font sur chaque page.

GET https://www.clarity.ms/export-data/api/v1/project-live-insights, jeton du projet (Settings > Data Export).
Limites officielles : 1 à 3 derniers jours seulement, 3 dimensions, 1 000 lignes, 10 appels par jour et par projet.
On fait donc un relevé quotidien (dernières 24 h) que l'on cumule. Pas d'enregistrements ni de heatmaps par l'API.
Les noms de champs des métriques autres que « Traffic » ne sont pas documentés : le parseur est tolérant.
"""
from __future__ import annotations

API = "https://www.clarity.ms/export-data/api/v1/project-live-insights"

# Nom de la métrique Clarity -> notre clé
METRICS = {
    "traffic": "sessions",
    "scroll depth": "defilement",
    "engagement time": "engagement",
    "dead click count": "clics_morts",
    "rage click count": "clics_rage",
    "quickback click": "retours_rapides",
    "excessive scroll": "defilement_excessif",
    "script error count": "erreurs_js",
    "error click count": "clics_erreur",
}
DIMENSIONS = ("URL", "Device", "Channel", "Source", "OS", "Browser", "Country/Region", "Medium", "Campaign")
# Champs probables par type de métrique, du plus au moins utile
PCT_FIELDS = ("sessionsWithMetricPercentage", "percentage", "Percentage")
AVG_FIELDS = ("averageScrollDepth", "average", "activeTime", "averageActiveTime", "totalTime")
COUNT_FIELDS = ("totalSessionCount", "sessionsCount", "subTotal", "count")


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def parse(data: list[dict], dims: tuple[str, ...]) -> list[dict]:
    """Une ligne par combinaison de dimensions (ex. URL × Device), avec nos métriques."""
    rows: dict[tuple, dict] = {}
    for block in data or []:
        key = METRICS.get(str(block.get("metricName", "")).strip().lower())
        if not key:
            continue
        for info in block.get("information") or []:
            dim_vals = tuple(str(info.get(d, "")) for d in dims)
            row = rows.setdefault(dim_vals, {d: v for d, v in zip(dims, dim_vals)})
            if key == "sessions":
                row["sessions"] = _num(info.get("totalSessionCount")) or 0
                row["sessions_robots"] = _num(info.get("totalBotSessionCount")) or 0
                row["pages_par_session"] = _num(info.get("PagesPerSessionPercentage"))
                continue
            fields = AVG_FIELDS if key in ("defilement", "engagement") else PCT_FIELDS
            val = next((_num(info[f]) for f in fields if f in info and _num(info[f]) is not None), None)
            if val is None:  # format inconnu : premier nombre qui n'est pas une dimension
                val = next((_num(v) for k, v in info.items() if k not in DIMENSIONS and _num(v) is not None), None)
            if val is not None:
                row[key] = val
            n = next((_num(info[f]) for f in COUNT_FIELDS if f in info and _num(info[f]) is not None), None)
            if n is not None:
                row[key + "_sessions"] = n
    return list(rows.values())


class Clarity:
    def __init__(self, token: str, project_id: str = ""):
        self.token = token
        self.project_id = project_id

    def insights(self, dims: tuple[str, ...] = ("URL", "Device"), days: int = 1) -> list[dict]:
        import httpx

        params = {"numOfDays": max(1, min(3, days))}
        for i, d in enumerate(dims[:3], start=1):
            params[f"dimension{i}"] = d
        r = httpx.get(API, params=params, timeout=60,
                      headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        r.raise_for_status()
        return parse(r.json(), tuple(dims[:3]))

    def dashboard_url(self) -> str:
        return f"https://clarity.microsoft.com/projects/view/{self.project_id}/impressions" if self.project_id else \
            "https://clarity.microsoft.com/projects"

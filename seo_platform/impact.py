"""Mesure d'impact : chaque action appliquée est comparée à sa situation de départ à J+14 et J+28."""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urlparse

from .db import Database, now_iso
from .sources.gsc import GSC_LAG_DAYS, SearchConsole

SCHEMA = """
CREATE TABLE IF NOT EXISTS impacts (
    proposal_id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    applied_on TEXT NOT NULL,
    baseline_json TEXT,
    d14_json TEXT,
    d28_json TEXT,
    updated_at TEXT
);
"""


def ensure_schema(db: Database) -> None:
    with db.tx() as c:
        c.executescript(SCHEMA)


def target_url(proposal: dict, site_url: str) -> str | None:
    d = proposal["payload"]
    if proposal["kind"] in ("meta_update", "owner_action"):
        return d.get("url") or None
    if proposal["kind"] == "article_draft":
        return d.get("url_publiee") or d.get("url_existante") or site_url.rstrip("/") + "/blog/" + d.get("slug", "")
    return None


def page_metrics(gsc: SearchConsole, url: str, start: date, end: date) -> dict:
    path = urlparse(url).path or "/"
    rows = gsc.query(start, end, ["page"], row_limit=50, filters={"page": path if path != "/" else url})
    rows = [r for r in rows if (urlparse(r.keys[0]).path or "/").rstrip("/") == path.rstrip("/")] or rows[:1]
    clicks = sum(r.clicks for r in rows)
    imps = sum(r.impressions for r in rows)
    pos = sum(r.position * r.impressions for r in rows) / imps if imps else 0
    return {"periode": [start.isoformat(), end.isoformat()], "clics": round(clicks), "impressions": round(imps),
            "ctr": round(clicks / imps, 4) if imps else 0, "position": round(pos, 1)}


def track(db: Database, gsc: SearchConsole | None, site_url: str, today: date) -> list[dict]:
    """Crée les lignes de suivi des actions appliquées et mesure celles qui arrivent à échéance."""
    ensure_schema(db)
    if gsc is None:
        return []
    known = {r["proposal_id"] for r in db._conn.execute("SELECT proposal_id FROM impacts")}
    for p in db.list_proposals(status="applied", limit=500):
        if p["id"] in known or not p.get("applied_at"):
            continue
        url = target_url(p, site_url)
        if not url:
            continue
        applied = date.fromisoformat(p["applied_at"][:10])
        baseline = page_metrics(gsc, url, applied - timedelta(days=14), applied - timedelta(days=1))
        with db.tx() as c:
            c.execute(
                "INSERT INTO impacts (proposal_id, url, applied_on, baseline_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                (p["id"], url, applied.isoformat(), json.dumps(baseline), now_iso()),
            )
    measured = []
    for row in db._conn.execute("SELECT * FROM impacts WHERE d28_json IS NULL").fetchall():
        applied = date.fromisoformat(row["applied_on"])
        for days, col in ((14, "d14_json"), (28, "d28_json")):
            if row[col] is None and today - timedelta(days=GSC_LAG_DAYS) >= applied + timedelta(days=days):
                m = page_metrics(gsc, row["url"], applied + timedelta(days=days - 13), applied + timedelta(days=days))
                with db.tx() as c:
                    c.execute(f"UPDATE impacts SET {col} = ?, updated_at = ? WHERE proposal_id = ?",
                              (json.dumps(m), now_iso(), row["proposal_id"]))
                measured.append({"proposal_id": row["proposal_id"], "jours": days})
    return measured


def summary(db: Database, limit: int = 20) -> list[dict]:
    """Résultats des actions passées, pour que le Director apprenne de ce qui marche."""
    ensure_schema(db)
    out = []
    for row in db._conn.execute("SELECT * FROM impacts ORDER BY applied_on DESC LIMIT ?", (limit,)):
        p = db.get_proposal(row["proposal_id"]) or {}
        out.append({
            "action": p.get("title"),
            "url": row["url"],
            "appliquee_le": row["applied_on"],
            "avant_14j": json.loads(row["baseline_json"]) if row["baseline_json"] else None,
            "j14_sur_14j": json.loads(row["d14_json"]) if row["d14_json"] else "pas encore mesuré",
            "j28_sur_14j": json.loads(row["d28_json"]) if row["d28_json"] else "pas encore mesuré",
            "critere_succes": (p.get("payload") or {}).get("mission", {}).get("critere_succes"),
            "impact_attendu": (p.get("payload") or {}).get("mission", {}).get("impact_attendu"),
            "score_priorite": (p.get("payload") or {}).get("mission", {}).get("score_priorite"),
        })
    return out

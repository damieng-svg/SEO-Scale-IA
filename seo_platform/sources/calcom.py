"""cal.com : import automatique des réservations d'analyse offerte dans le registre des rendez-vous."""
from __future__ import annotations

from datetime import date, timedelta

API = "https://api.cal.com/v2/bookings"
VERSION = "2026-05-01"


class CalCom:
    def __init__(self, api_key: str):
        self.key = api_key

    def bookings(self, since: date) -> list[dict]:
        import httpx

        out, cursor = [], None
        for _ in range(20):
            params = {"afterStart": since.isoformat(), "limit": 100}
            if cursor:
                params["cursor"] = cursor
            r = httpx.get(API, params=params, timeout=60,
                          headers={"Authorization": f"Bearer {self.key}", "cal-api-version": VERSION})
            r.raise_for_status()
            body = r.json()
            out += body.get("data") or []
            page = body.get("pagination") or {}
            cursor = page.get("nextCursor")
            if not page.get("hasMore") or not cursor:
                break
        return out


def sync(db, cal: CalCom, today: date, days: int = 60) -> int:
    """Ajoute au registre les réservations absentes (source « inconnue », à compléter par Damien). Aucun nom stocké."""
    from .. import leads

    added = 0
    for b in cal.bookings(today - timedelta(days=days)):
        uid = str(b.get("uid") or b.get("id") or "")
        if not uid or b.get("status") in ("cancelled", "rejected") or leads.has_external(db, f"cal:{uid}"):
            continue
        start = (b.get("start") or "")[:10]
        meta = b.get("metadata") or {}
        page = meta.get("page") or meta.get("utm_source") or ""
        leads.add(db, day=start or today.isoformat(), source="inconnue", canal="cal.com",
                  statut="faite" if start and start < today.isoformat() else "a_venir",
                  note=(f"Importé de cal.com ({(b.get('eventType') or {}).get('slug', '')})"
                        + (f", page : {page}" if page else "")), ext_id=f"cal:{uid}")
        added += 1
    return added

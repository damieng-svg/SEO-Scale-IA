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

    def event_types(self) -> list[dict]:
        """Types de rendez-vous : durée et questions du formulaire (format de l'API v2, non vérifié en direct)."""
        import httpx

        r = httpx.get("https://api.cal.com/v2/event-types", timeout=60,
                      headers={"Authorization": f"Bearer {self.key}", "cal-api-version": "2024-06-14"})
        r.raise_for_status()
        data = r.json().get("data") or []
        if isinstance(data, dict):  # certaines versions groupent par profil
            data = [et for g in data.get("eventTypeGroups", []) for et in g.get("eventTypes", [])]
        return [{"titre": et.get("title"), "slug": et.get("slug"),
                 "duree_min": et.get("lengthInMinutes") or et.get("length"),
                 "questions": [{"nom": f.get("label") or f.get("name") or f.get("slug"),
                                "obligatoire": bool(f.get("required"))}
                               for f in (et.get("bookingFields") or []) if not f.get("hidden")],
                 "delai_min_minutes": et.get("minimumBookingNotice")} for et in data]


def origin_page(b: dict) -> str:
    """Page du site marquée dans le lien cal.com : ?utm_content=contact (ou question cachée « page »).

    Où cal.com range ces valeurs dans l'API v2 n'est pas documenté : on cherche aux endroits plausibles."""
    places = [b.get("metadata") or {}, b.get("tracking") or {}, b.get("utm") or {},
              b.get("bookingFieldsResponses") or {}, b.get("responses") or {}]
    for d in places:
        if not isinstance(d, dict):
            continue
        for k in ("utm_content", "utmContent", "page"):
            v = d.get(k)
            if isinstance(v, dict):
                v = v.get("value")
            if v:
                return str(v).strip()[:80]
    return ""


def sync(db, cal: CalCom, today: date, days: int = 60) -> int:
    """Ajoute au registre les réservations absentes (source « inconnue », à compléter par Damien). Aucun nom stocké."""
    from .. import leads

    added = 0
    for b in cal.bookings(today - timedelta(days=days)):
        uid = str(b.get("uid") or b.get("id") or "")
        if not uid or b.get("status") in ("cancelled", "rejected") or leads.has_external(db, f"cal:{uid}"):
            continue
        start = (b.get("start") or "")[:10]
        page = origin_page(b)
        leads.add(db, day=start or today.isoformat(), source="inconnue", canal="cal.com",
                  statut="faite" if start and start < today.isoformat() else "a_venir",
                  note=(f"Importé de cal.com ({(b.get('eventType') or {}).get('slug', '')})"
                        + (f", page : {page}" if page else "")), ext_id=f"cal:{uid}", page_origine=page)
        added += 1
    return added

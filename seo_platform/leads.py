"""Registre des rendez-vous (analyses offertes) : la seule vraie mesure du business.

Damien note chaque rendez-vous et sa source (demandée pendant l'appel). Les agents s'en servent
pour savoir si le SEO apporte réellement des cabinets. Aucune donnée nominative : matière et ville suffisent.
"""
from __future__ import annotations

from datetime import date, timedelta

from .db import Database, now_iso

SOURCES = {
    "google": "Google (recherche)",
    "ia": "IA (ChatGPT, Mistral…)",
    "reseau": "Bouche-à-oreille / réseau",
    "linkedin": "LinkedIn",
    "autre": "Autre",
    "inconnue": "Inconnue",
}
ORGANIC = ("google", "ia")
CANAUX = ("cal.com", "WhatsApp", "Téléphone")
STATUTS = {"a_venir": "À venir", "faite": "Analyse faite", "signe": "Signé", "perdu": "Perdu"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS rendez_vous (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    day TEXT NOT NULL,
    source TEXT NOT NULL,
    canal TEXT NOT NULL,
    matiere TEXT,
    ville TEXT,
    statut TEXT NOT NULL DEFAULT 'a_venir',
    note TEXT
);
"""


def ensure_schema(db: Database) -> None:
    with db.tx() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(rendez_vous)")}
        if "ext_id" not in cols:
            c.execute("ALTER TABLE rendez_vous ADD COLUMN ext_id TEXT")


def has_external(db: Database, ext_id: str) -> bool:
    ensure_schema(db)
    return db._conn.execute("SELECT 1 FROM rendez_vous WHERE ext_id = ?", (ext_id,)).fetchone() is not None


def add(db: Database, *, day: str, source: str, canal: str, matiere: str = "", ville: str = "",
        statut: str = "a_venir", note: str = "", ext_id: str | None = None) -> int:
    ensure_schema(db)
    if source not in SOURCES or statut not in STATUTS:
        raise ValueError("source ou statut inconnu")
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO rendez_vous (created_at, day, source, canal, matiere, ville, statut, note, ext_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), day, source, canal, matiere.strip(), ville.strip(), statut, note.strip(), ext_id))
        return cur.lastrowid


def set_status(db: Database, rdv_id: int, statut: str | None = None, source: str | None = None) -> None:
    if statut and statut not in STATUTS or source and source not in SOURCES:
        raise ValueError("statut ou source inconnu")
    with db.tx() as c:
        if statut:
            c.execute("UPDATE rendez_vous SET statut = ? WHERE id = ?", (statut, rdv_id))
        if source:
            c.execute("UPDATE rendez_vous SET source = ? WHERE id = ?", (source, rdv_id))


def list_all(db: Database, limit: int = 100) -> list[dict]:
    ensure_schema(db)
    rows = db._conn.execute("SELECT * FROM rendez_vous ORDER BY day DESC, id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def summary(db: Database, today: date, objectif_mensuel: int | None = None) -> dict:
    """Mois en cours et 90 derniers jours, par source. Donné au Director et à l'Analyst."""
    rows = list_all(db, limit=1000)
    month = today.replace(day=1).isoformat()
    since90 = (today - timedelta(days=90)).isoformat()

    def stats(items):
        return {
            "rendez_vous": len(items),
            "dont_google_ou_ia": sum(r["source"] in ORGANIC for r in items),
            "signes": sum(r["statut"] == "signe" for r in items),
            "signes_google_ou_ia": sum(r["statut"] == "signe" and r["source"] in ORGANIC for r in items),
            "source_a_completer": sum(r["source"] == "inconnue" for r in items),
            "par_source": {SOURCES[k]: n for k in SOURCES if (n := sum(r["source"] == k for r in items))},
        }

    cur = [r for r in rows if r["day"] >= month]
    return {
        "renseigne": bool(rows),
        "mois_en_cours": stats(cur) | ({"objectif_analyses": objectif_mensuel} if objectif_mensuel else {}),
        "90_jours": stats([r for r in rows if r["day"] >= since90]),
        "derniers": [{k: r[k] for k in ("day", "source", "matiere", "ville", "statut")} for r in rows[:10]],
    }

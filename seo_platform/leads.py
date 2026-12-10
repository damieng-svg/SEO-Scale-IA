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
STATUTS = {"a_venir": "À venir", "faite": "Analyse faite", "signe": "Signé", "perdu": "Perdu",
           "absent": "Pas venu"}
# Pourquoi une analyse faite n'a pas signé (demandé à Damien : 10 secondes, sert à l'agent Conversion)
RAISONS = {"prix": "Prix", "timing": "Pas le bon moment", "deja_agence": "A déjà une agence / un prestataire",
           "pas_convaincu": "Pas convaincu par le SEO", "garantie": "Doute sur la garantie / les résultats",
           "exclusivite": "Exclusivité déjà prise", "hors_cible": "Hors cible", "autre": "Autre"}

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
        if "montant" not in cols:  # montant du contrat signé, en € TTC
            c.execute("ALTER TABLE rendez_vous ADD COLUMN montant REAL")
        if "page_origine" not in cols:  # page du site d'où vient la réservation cal.com (utm_content)
            c.execute("ALTER TABLE rendez_vous ADD COLUMN page_origine TEXT")
        if "raison" not in cols:  # raison de la non-signature (clé de RAISONS)
            c.execute("ALTER TABLE rendez_vous ADD COLUMN raison TEXT")


def has_external(db: Database, ext_id: str) -> bool:
    ensure_schema(db)
    return db._conn.execute("SELECT 1 FROM rendez_vous WHERE ext_id = ?", (ext_id,)).fetchone() is not None


def add(db: Database, *, day: str, source: str, canal: str, matiere: str = "", ville: str = "",
        statut: str = "a_venir", note: str = "", ext_id: str | None = None, montant: float | None = None,
        raison: str = "", page_origine: str = "") -> int:
    ensure_schema(db)
    if source not in SOURCES or statut not in STATUTS or raison and raison not in RAISONS:
        raise ValueError("source, statut ou raison inconnu")
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO rendez_vous (created_at, day, source, canal, matiere, ville, statut, note, ext_id, montant, "
            "raison, page_origine) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), day, source, canal, matiere.strip(), ville.strip(), statut, note.strip(), ext_id,
             montant if montant and montant > 0 else None, raison or None, page_origine.strip() or None))
        return cur.lastrowid


def parse_montant(raw: str | None) -> float | None:
    """« 3 000 », « 3000,50 », « 3000 € » -> 3000.0 ; vide ou invalide -> None."""
    txt = (raw or "").replace("€", "").replace("\u202f", "").replace(" ", "").replace(",", ".").strip()
    try:
        val = float(txt)
    except ValueError:
        return None
    return val if val > 0 else None


def set_status(db: Database, rdv_id: int, statut: str | None = None, source: str | None = None,
               montant: float | None = None, raison: str | None = None) -> None:
    if statut and statut not in STATUTS or source and source not in SOURCES or raison and raison not in RAISONS:
        raise ValueError("statut, source ou raison inconnu")
    ensure_schema(db)
    with db.tx() as c:
        if raison:
            c.execute("UPDATE rendez_vous SET raison = ? WHERE id = ?", (raison, rdv_id))
        if montant is not None:
            c.execute("UPDATE rendez_vous SET montant = ? WHERE id = ?", (montant if montant > 0 else None, rdv_id))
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
        signed = [r for r in items if r["statut"] == "signe"]
        valued = [r for r in signed if r.get("montant")]
        ca = lambda rs: round(sum(r.get("montant") or 0 for r in rs))  # noqa: E731
        return {
            "rendez_vous": len(items),
            "dont_google_ou_ia": sum(r["source"] in ORGANIC for r in items),
            "signes": sum(r["statut"] == "signe" for r in items),
            "signes_google_ou_ia": sum(r["statut"] == "signe" and r["source"] in ORGANIC for r in items),
            "source_a_completer": sum(r["source"] == "inconnue" for r in items),
            "par_source": {SOURCES[k]: n for k in SOURCES if (n := sum(r["source"] == k for r in items))},
            "ca_signe_eur": ca(signed),
            "ca_signe_google_ou_ia_eur": ca([r for r in signed if r["source"] in ORGANIC]),
            "panier_moyen_eur": round(ca(valued) / len(valued)) if valued else None,
            "signes_sans_montant": len(signed) - len(valued),
            "ca_par_source": {SOURCES[k]: v for k in SOURCES if (v := ca([r for r in signed if r["source"] == k]))},
            "ca_par_matiere": dict(sorted(
                {m: ca([r for r in signed if (r["matiere"] or "non précisée") == m])
                 for m in {(r["matiere"] or "non précisée") for r in signed}}.items(), key=lambda x: -x[1])),
        }

    cur = [r for r in rows if r["day"] >= month]
    return {
        "renseigne": bool(rows),
        "mois_en_cours": stats(cur) | ({"objectif_analyses": objectif_mensuel} if objectif_mensuel else {}),
        "90_jours": stats([r for r in rows if r["day"] >= since90]),
        "derniers": [{k: r.get(k) for k in ("day", "source", "matiere", "ville", "statut", "montant", "raison")}
                     for r in rows[:10]],
        "objections_90_jours": objections(rows, since90),
    }


def objections(rows: list[dict], since: str) -> dict:
    """Raisons des analyses perdues, de la plus fréquente à la moins fréquente."""
    lost = [r for r in rows if r["day"] >= since and r["statut"] == "perdu"]
    counts: dict[str, int] = {}
    for r in lost:
        label = RAISONS.get(r.get("raison") or "", "Non renseignée")
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1]))

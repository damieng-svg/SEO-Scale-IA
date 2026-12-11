"""Stockage SQLite : exécutions, propositions des agents, retours de Damien."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    brief_json TEXT,
    log TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    run_id INTEGER,
    agent TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    compliance_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    parent_id INTEGER,
    feedback TEXT,
    decided_at TEXT,
    applied_at TEXT,
    apply_result TEXT,
    dedup_key TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    proposal_id INTEGER NOT NULL,
    agent TEXT NOT NULL,
    kind TEXT NOT NULL,
    verdict TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metrics (
    day TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL
);
"""

# Statuts d'une proposition
PENDING = "pending"            # en attente de validation
APPROVED = "approved"          # validée, en attente d'application
REVISION = "needs_revision"    # à corriger par l'agent au prochain passage
REJECTED = "rejected"
APPLIED = "applied"            # appliquée (Webflow ou étape suivante lancée)
APPLY_FAILED = "apply_failed"
SUPERSEDED = "superseded"      # remplacée par une version corrigée

DEFAULT_GUIDE = """# Guide éditorial seo-avocat.fr

- Cible : avocats et cabinets d'avocats français (associés, avocats installés, collaborateurs qui s'installent).
- Ton : direct, concret, chiffré, sans jargon marketing. Vouvoiement.
- Angle : on compte les dossiers signés, pas les visites.
- Toujours rappeler le cadre déontologique (RIN, art. 10) quand on parle de publicité ou d'acquisition.
- Ne jamais promettre un classement ou un nombre de clients garanti dans un contenu éditorial.
- Appel à l'action principal : « Réserver mon analyse offerte » (30 min).
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class _Result:
    """Résultat déjà lu : la connexion est partagée entre le site et les agents (fils différents)."""

    def __init__(self, cur):
        self._rows = cur.fetchall() if cur.description else []
        self.lastrowid, self.rowcount, self.description = cur.lastrowid, cur.rowcount, cur.description

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _LockedConn:
    """Connexion SQLite partagée, utilisée par un seul fil à la fois."""

    def __init__(self, conn: sqlite3.Connection):
        import threading

        self.raw, self.lock = conn, threading.RLock()

    def execute(self, *args):
        with self.lock:
            return _Result(self.raw.execute(*args))

    def executemany(self, *args):
        with self.lock:
            return _Result(self.raw.executemany(*args))

    def executescript(self, script: str):
        with self.lock:
            return self.raw.executescript(script)

    def commit(self):
        with self.lock:
            self.raw.commit()

    def rollback(self):
        with self.lock:
            self.raw.rollback()


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        raw = sqlite3.connect(self.path, check_same_thread=False)
        raw.row_factory = sqlite3.Row
        raw.executescript(SCHEMA)
        raw.commit()
        self._conn = _LockedConn(raw)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn.lock:  # toute la transaction dans le même fil
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---- runs -----------------------------------------------------------
    def start_run(self) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO runs (started_at) VALUES (?)", (now_iso(),))
            return int(cur.lastrowid)

    def log_run(self, run_id: int, message: str) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE runs SET log = log || ? WHERE id = ?",
                (f"[{now_iso()}] {message}\n", run_id),
            )

    def finish_run(self, run_id: int, status: str, brief: dict | None) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE runs SET finished_at = ?, status = ?, brief_json = ? WHERE id = ?",
                (now_iso(), status, json.dumps(brief, ensure_ascii=False) if brief else None, run_id),
            )

    def latest_run(self) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM runs WHERE status != 'running' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _run(row)

    def list_runs(self, limit: int = 30) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
        return [_run(r) for r in rows]

    # ---- proposals ------------------------------------------------------
    def add_proposal(
        self,
        *,
        agent: str,
        kind: str,
        title: str,
        summary: str = "",
        payload: dict | None = None,
        compliance: dict | None = None,
        run_id: int | None = None,
        parent_id: int | None = None,
        dedup_key: str | None = None,
        status: str = PENDING,
    ) -> int:
        with self.tx() as c:
            cur = c.execute(
                """INSERT INTO proposals (created_at, run_id, agent, kind, title, summary,
                       payload_json, compliance_json, status, parent_id, dedup_key)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    now_iso(), run_id, agent, kind, title, summary,
                    json.dumps(payload or {}, ensure_ascii=False),
                    json.dumps(compliance, ensure_ascii=False) if compliance else None,
                    status, parent_id, dedup_key,
                ),
            )
            return int(cur.lastrowid)

    def get_proposal(self, pid: int) -> dict | None:
        row = self._conn.execute("SELECT * FROM proposals WHERE id = ?", (pid,)).fetchone()
        return _proposal(row)

    def list_proposals(self, status: str | list[str] | None = None, kind: str | None = None,
                       limit: int = 200) -> list[dict]:
        q, args = "SELECT * FROM proposals WHERE 1=1", []
        if status:
            statuses = [status] if isinstance(status, str) else status
            q += f" AND status IN ({','.join('?' * len(statuses))})"
            args += statuses
        if kind:
            q += " AND kind = ?"
            args.append(kind)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [_proposal(r) for r in self._conn.execute(q, args)]

    def has_open_dedup(self, dedup_key: str) -> bool:
        """Vrai si une proposition équivalente est en attente, validée ou récemment rejetée."""
        row = self._conn.execute(
            """SELECT 1 FROM proposals WHERE dedup_key = ? AND (
                   status IN ('pending', 'approved', 'needs_revision')
                   OR (status IN ('rejected', 'applied') AND created_at > datetime('now', '-30 days'))
               ) LIMIT 1""",
            (dedup_key,),
        ).fetchone()
        return row is not None

    def update_compliance(self, pid: int, compliance: dict | None) -> None:
        with self.tx() as c:
            c.execute("UPDATE proposals SET compliance_json = ? WHERE id = ?",
                      (json.dumps(compliance, ensure_ascii=False) if compliance else None, pid))

    def update_payload(self, pid: int, payload: dict) -> None:
        with self.tx() as c:
            c.execute("UPDATE proposals SET payload_json = ? WHERE id = ?",
                      (json.dumps(payload, ensure_ascii=False), pid))

    def set_status(self, pid: int, status: str, **fields: Any) -> None:
        sets, args = ["status = ?"], [status]
        for key in ("feedback", "decided_at", "applied_at", "apply_result"):
            if key in fields:
                sets.append(f"{key} = ?")
                args.append(fields[key])
        args.append(pid)
        with self.tx() as c:
            c.execute(f"UPDATE proposals SET {', '.join(sets)} WHERE id = ?", args)

    def decide(self, pid: int, verdict: str, comment: str = "") -> dict:
        """Enregistre la décision de Damien : approve | revise | reject."""
        p = self.get_proposal(pid)
        if p is None:
            raise KeyError(pid)
        status = {"approve": APPROVED, "revise": REVISION, "reject": REJECTED}[verdict]
        self.set_status(pid, status, feedback=comment or None, decided_at=now_iso())
        with self.tx() as c:
            c.execute(
                """INSERT INTO feedback (created_at, proposal_id, agent, kind, verdict, comment)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (now_iso(), pid, p["agent"], p["kind"], verdict, comment),
            )
        return self.get_proposal(pid)  # type: ignore[return-value]

    def recent_feedback(self, agent: str | None = None, limit: int = 15) -> list[dict]:
        q, args = "SELECT f.*, p.title FROM feedback f JOIN proposals p ON p.id = f.proposal_id", []
        q += " WHERE f.comment != ''"
        if agent:
            q += " AND f.agent = ?"
            args.append(agent)
        q += " ORDER BY f.id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self._conn.execute(q, args)]

    # ---- kv / guide -----------------------------------------------------
    def get_kv(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete_kv(self, key: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM kv WHERE key = ?", (key,))

    def editorial_guide(self) -> str:
        return self.get_kv("editorial_guide", DEFAULT_GUIDE)

    # ---- metrics --------------------------------------------------------
    def save_metrics(self, day: str, payload: dict) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO metrics (day, payload_json) VALUES (?, ?) "
                "ON CONFLICT(day) DO UPDATE SET payload_json = excluded.payload_json",
                (day, json.dumps(payload, ensure_ascii=False)),
            )

    def latest_metrics(self) -> dict | None:
        row = self._conn.execute("SELECT * FROM metrics ORDER BY day DESC LIMIT 1").fetchone()
        return {"day": row["day"], **json.loads(row["payload_json"])} if row else None


def _proposal(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d.pop("payload_json") or "{}")
    raw = d.pop("compliance_json")
    d["compliance"] = json.loads(raw) if raw else None
    return d


def _run(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    raw = d.pop("brief_json")
    d["brief"] = json.loads(raw) if raw else None
    return d

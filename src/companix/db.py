"""Base SQLite : lots, pages, transitions, courriers, délais, file de travaux, journal.

Une connexion par fil d'exécution, mode WAL (lectures de l'interface pendant que le pipeline écrit).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    page_count INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'en_file',         -- en_file | en_cours | pret | erreur
    stage TEXT NOT NULL DEFAULT '',
    progress_done INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    uploaded_by TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    reviewed_at TEXT,
    reviewed_by TEXT,
    seg_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'a_faire',         -- a_faire | ok
    blank INTEGER NOT NULL DEFAULT 0,
    discarded INTEGER NOT NULL DEFAULT 0,           -- hors courrier : page blanche ou feuille séparatrice
    text TEXT NOT NULL DEFAULT '',
    text_source TEXT NOT NULL DEFAULT '',           -- couche_texte | vlm | tesseract
    features TEXT NOT NULL DEFAULT '{}',
    qr_payloads TEXT NOT NULL DEFAULT '[]',
    letter_id INTEGER,
    UNIQUE (batch_id, idx)
);

CREATE TABLE IF NOT EXISTS transitions (
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,                           -- page qui suit la transition
    prev_idx INTEGER NOT NULL,
    score REAL NOT NULL,
    confidence REAL NOT NULL,
    boundary INTEGER NOT NULL,
    source TEXT NOT NULL,                           -- regles | modele | humain
    votes TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (batch_id, idx)
);

CREATE TABLE IF NOT EXISTS letters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    page_indexes TEXT NOT NULL,
    page_first INTEGER NOT NULL,
    page_last INTEGER NOT NULL,
    pdf_path TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1,
    review TEXT NOT NULL DEFAULT 'auto',            -- auto | a_verifier | valide
    status TEXT NOT NULL DEFAULT 'nouveau',         -- nouveau | traite | archive
    paid INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    analysis_status TEXT NOT NULL DEFAULT 'en_attente',  -- en_attente | ok | indisponible | erreur
    analysis_error TEXT NOT NULL DEFAULT '',
    analysis TEXT NOT NULL DEFAULT '{}',
    qr TEXT NOT NULL DEFAULT 'null',
    flags TEXT NOT NULL DEFAULT '[]',
    doc_type TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    doc_date TEXT,
    amount REAL,
    currency TEXT,
    due_date TEXT,
    urgency TEXT NOT NULL DEFAULT 'normale',
    text TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deadlines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    letter_id INTEGER NOT NULL REFERENCES letters(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    due_date TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,                           -- qr | modele | regle
    evidence TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ouvert',          -- ouvert | fait | ignore
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,                             -- traiter_lot | analyser_courrier
    target_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'en_file',         -- en_file | en_cours | fait | erreur
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pages_batch ON pages(batch_id, idx);
CREATE INDEX IF NOT EXISTS idx_letters_batch ON letters(batch_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_letters_status ON letters(status, due_date);
CREATE INDEX IF NOT EXISTS idx_deadlines_due ON deadlines(status, due_date);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS letters_fts USING fts5(
    sender, subject, summary, text, tokenize = 'unicode61 remove_diacritics 2'
);
"""


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_date(timestamp: str) -> date:
    """Jour local d'un horodatage UTC de la base (un lot déposé à 0 h 30 est reçu « aujourd'hui »)."""
    moment = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return moment.astimezone().date()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.has_fts = False
        self._init_schema()

    # --- connexions ---------------------------------------------------------------------------
    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def _init_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        try:
            self.conn.executescript(FTS_SCHEMA)
            self.has_fts = True
        except sqlite3.OperationalError:
            self.has_fts = False  # SQLite sans FTS5 : la recherche se rabat sur LIKE
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
        )

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn
        if conn.in_transaction:  # transaction déjà ouverte par l'appelant
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    # --- accès génériques -----------------------------------------------------------------------
    def all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def run(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.conn.execute(sql, params).fetchone()
        return row[0] if row else None

    def update(self, table: str, row_id: int, **fields: Any) -> None:
        if not fields:
            return
        if table in ("batches", "letters"):
            fields.setdefault("updated_at", now_iso())
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE {table} SET {cols} WHERE id = ?", (*fields.values(), row_id))  # noqa: S608

    # --- journal --------------------------------------------------------------------------------
    def audit(self, actor: str, action: str, target: str = "", detail: Any = None) -> None:
        self.conn.execute(
            "INSERT INTO audit(ts, actor, action, target, detail) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), actor or "local", action, target, dumps(detail) if detail is not None else ""),
        )

    # --- file de travaux ------------------------------------------------------------------------
    def enqueue(self, kind: str, target_id: int) -> int:
        """Ajoute un travail, sauf si le même attend déjà."""
        existing = self.one(
            "SELECT id FROM jobs WHERE kind = ? AND target_id = ? AND status = 'en_file'", (kind, target_id)
        )
        if existing:
            return int(existing["id"])
        cur = self.conn.execute(
            "INSERT INTO jobs(kind, target_id, created_at) VALUES (?, ?, ?)", (kind, target_id, now_iso())
        )
        return int(cur.lastrowid)

    def claim_job(self) -> sqlite3.Row | None:
        with self.tx() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE status = 'en_file' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = 'en_cours', started_at = ?, attempts = attempts + 1 WHERE id = ?",
                (now_iso(), row["id"]),
            )
            return row

    def finish_job(self, job_id: int, error: str = "") -> None:
        self.conn.execute(
            "UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE id = ?",
            ("erreur" if error else "fait", error[:2000], now_iso(), job_id),
        )

    def requeue_interrupted_jobs(self) -> int:
        cur = self.conn.execute("UPDATE jobs SET status = 'en_file' WHERE status = 'en_cours'")
        return cur.rowcount

    def pending_jobs(self) -> int:
        return int(self.scalar("SELECT COUNT(*) FROM jobs WHERE status IN ('en_file', 'en_cours')") or 0)

    # --- recherche ------------------------------------------------------------------------------
    def index_letter(self, letter_id: int) -> None:
        if not self.has_fts:
            return
        row = self.one("SELECT sender, subject, summary, text FROM letters WHERE id = ?", (letter_id,))
        self.conn.execute("DELETE FROM letters_fts WHERE rowid = ?", (letter_id,))
        if row:
            self.conn.execute(
                "INSERT INTO letters_fts(rowid, sender, subject, summary, text) VALUES (?, ?, ?, ?, ?)",
                (letter_id, row["sender"], row["subject"], row["summary"], row["text"]),
            )

    def unindex_letter(self, letter_id: int) -> None:
        if self.has_fts:
            self.conn.execute("DELETE FROM letters_fts WHERE rowid = ?", (letter_id,))

    def search_letters(self, query: str, limit: int = 100) -> list[sqlite3.Row]:
        terms = [t for t in "".join(ch if ch.isalnum() else " " for ch in query).split() if t]
        if not terms:
            return []
        if self.has_fts:
            match = " ".join(f'"{t}"*' for t in terms)
            return self.all(
                "SELECT l.* FROM letters_fts f JOIN letters l ON l.id = f.rowid "
                "WHERE letters_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, limit),
            )
        clauses = " AND ".join(
            "(sender LIKE ? OR subject LIKE ? OR summary LIKE ? OR text LIKE ?)" for _ in terms
        )
        params: list[Any] = []
        for t in terms:
            params += [f"%{t}%"] * 4
        return self.all(
            f"SELECT * FROM letters WHERE {clauses} ORDER BY id DESC LIMIT ?",  # noqa: S608
            (*params, limit),
        )

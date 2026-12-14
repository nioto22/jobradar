"""Persistance SQLite : sources, annonces, analyses, correspondances, feedback, caches."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import JobAnalysis, RawJob, Source
from .redact import redact

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL,
    fail_count INTEGER NOT NULL DEFAULT 0,
    last_ok TEXT,
    last_error TEXT,
    total_jobs INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_runs (
    source_id TEXT NOT NULL,
    profile_id TEXT NOT NULL DEFAULT '',
    last_run TEXT NOT NULL,
    PRIMARY KEY (source_id, profile_id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    company TEXT,
    location TEXT,
    url TEXT NOT NULL,
    description TEXT,
    posted_at TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',   -- new | filtered | analyzed | error
    raw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_sources (
    job_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    via TEXT,
    PRIMARY KEY (job_id, source_id)
);
CREATE TABLE IF NOT EXISTS analyses (
    job_id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    model TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS matches (
    job_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    score INTEGER NOT NULL,
    reason TEXT,
    blockers TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, profile_id)
);
CREATE TABLE IF NOT EXISTS notifications (
    job_id TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL,
    message_id TEXT,
    best_profile TEXT,
    best_score INTEGER
);
CREATE TABLE IF NOT EXISTS feedback (
    job_id TEXT NOT NULL,
    action TEXT NOT NULL,                  -- like | nope | applied | draft
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_emails (
    message_key TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS page_cache (
    source_id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stats TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_matches_score ON matches(profile_id, score);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat(timespec="seconds")


class Database:
    """Petit repository thread-safe (le bot Telegram et le graphe tournent dans des threads différents)."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        # Journal classique (pas WAL) : le WAL repose sur de la mémoire partagée qui ne fonctionne pas
        # à travers un montage Docker Desktop / VM (risque de base corrompue si 2 processus l'ouvrent).
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        if "attempts" not in cols:   # migration douce
            self.conn.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            self.conn.commit()

    # ------------------------------------------------------------------ helpers
    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            self.conn.commit()
            return cur

    def _all(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def _one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    # ------------------------------------------------------------------ kv
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self._one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        self._exec("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ------------------------------------------------------------------ sources
    def upsert_source(self, source: Source, overwrite: bool = False) -> bool:
        """Ajoute une source. Retourne False si elle existait déjà (et overwrite=False)."""
        exists = self._one("SELECT id FROM sources WHERE id=?", (source.id,))
        if exists and not overwrite:
            return False
        self._exec(
            "INSERT INTO sources(id,data,enabled,added_at) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET data=excluded.data, enabled=excluded.enabled",
            (source.id, source.model_dump_json(), int(source.enabled), iso()),
        )
        return True

    def sync_seed_sources(self, seeds: list[Source]) -> None:
        """Les sources « seed » suivent le YAML ; celles ajoutées par le Scout sont conservées."""
        for s in seeds:
            row = self._one("SELECT enabled FROM sources WHERE id=?", (s.id,))
            if row is None:
                self.upsert_source(s)
            else:
                self._exec("UPDATE sources SET data=? WHERE id=?", (s.model_dump_json(), s.id))
                if not s.enabled:
                    self.set_source_enabled(s.id, False)

    def list_sources(self, enabled_only: bool = False) -> list[Source]:
        sql = "SELECT data, enabled FROM sources" + (" WHERE enabled=1" if enabled_only else "")
        out = []
        for row in self._all(sql + " ORDER BY id"):
            s = Source.model_validate_json(row["data"])
            s.enabled = bool(row["enabled"])
            out.append(s)
        return out

    def source_health(self) -> list[dict]:
        # redacted on read as well: rows written by older versions may hold a key
        return [{**r, "last_error": redact(r["last_error"] or "") or None} for r in self._all(
            "SELECT id, enabled, fail_count, last_ok, last_error, total_jobs FROM sources ORDER BY total_jobs DESC")]

    def set_source_enabled(self, source_id: str, enabled: bool) -> None:
        self._exec("UPDATE sources SET enabled=? WHERE id=?", (int(enabled), source_id))

    def record_source_result(self, source_id: str, ok: bool, n_jobs: int = 0, error: str | None = None) -> None:
        if ok:
            self._exec("UPDATE sources SET fail_count=0, last_ok=?, last_error=NULL, total_jobs=total_jobs+? WHERE id=?",
                       (iso(), n_jobs, source_id))
        else:
            self._exec("UPDATE sources SET fail_count=fail_count+1, last_error=? WHERE id=?",
                       ((error or "")[:500], source_id))

    def source_due(self, source_id: str, profile_id: str, min_interval_hours: float) -> bool:
        row = self._one("SELECT last_run FROM source_runs WHERE source_id=? AND profile_id=?", (source_id, profile_id))
        if not row:
            return True
        return now() - datetime.fromisoformat(row["last_run"]) >= timedelta(hours=min_interval_hours)

    def mark_source_run(self, source_id: str, profile_id: str) -> None:
        self._exec("INSERT INTO source_runs(source_id,profile_id,last_run) VALUES(?,?,?) "
                   "ON CONFLICT(source_id,profile_id) DO UPDATE SET last_run=excluded.last_run",
                   (source_id, profile_id, iso()))

    # ------------------------------------------------------------------ jobs
    def upsert_job(self, job: RawJob) -> tuple[str, bool]:
        """Insère ou fusionne une annonce. Retourne (job_id, is_new)."""
        job_id = job.fingerprint()
        existing = self._one("SELECT id, description FROM jobs WHERE id=?", (job_id,))
        if existing:
            # garder la description la plus riche (ex. API > e-mail d'alerte)
            if len(job.description or "") > len(existing["description"] or ""):
                self._exec("UPDATE jobs SET description=?, raw=? WHERE id=?",
                           (job.description, job.model_dump_json(), job_id))
            self._exec("UPDATE jobs SET last_seen=? WHERE id=?", (iso(), job_id))
            is_new = False
        else:
            self._exec(
                "INSERT INTO jobs(id,title,company,location,url,description,posted_at,first_seen,last_seen,status,raw) "
                "VALUES(?,?,?,?,?,?,?,?,?, 'new', ?)",
                (job_id, job.title, job.company, job.location, job.url, job.description,
                 iso(job.posted_at) if job.posted_at else None, iso(), iso(), job.model_dump_json()),
            )
            is_new = True
        self._exec("INSERT OR IGNORE INTO job_sources(job_id,source_id,url,via) VALUES(?,?,?,?)",
                   (job_id, job.source_id, job.url, job.via))
        return job_id, is_new

    def get_job(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM jobs WHERE id=?", (job_id,))
        return dict(row) if row else None

    def job_sources(self, job_id: str) -> list[dict]:
        return [dict(r) for r in self._all("SELECT * FROM job_sources WHERE job_id=?", (job_id,))]

    def jobs_with_status(self, status: str, limit: int = 1000) -> list[dict]:
        return [dict(r) for r in self._all(
            "SELECT * FROM jobs WHERE status=? ORDER BY first_seen DESC LIMIT ?", (status, limit))]

    def set_job_status(self, job_id: str, status: str) -> None:
        if status == "error":
            self._exec("UPDATE jobs SET status='error', attempts=attempts+1 WHERE id=?", (job_id,))
        else:
            self._exec("UPDATE jobs SET status=? WHERE id=?", (status, job_id))

    def requeue_errors(self, max_attempts: int = 3) -> int:
        """Remet en file les annonces dont l'analyse a échoué (clé API, réseau…)."""
        return self._exec("UPDATE jobs SET status='new' WHERE status='error' AND attempts < ?", (max_attempts,)).rowcount

    # ------------------------------------------------------------------ analyses & matches
    def save_analysis(self, job_id: str, analysis: JobAnalysis, model: str) -> None:
        self._exec("INSERT OR REPLACE INTO analyses(job_id,data,model,created_at) VALUES(?,?,?,?)",
                   (job_id, analysis.model_dump_json(), model, iso()))

    def get_analysis(self, job_id: str) -> JobAnalysis | None:
        row = self._one("SELECT data FROM analyses WHERE job_id=?", (job_id,))
        return JobAnalysis.model_validate_json(row["data"]) if row else None

    def save_match(self, job_id: str, profile_id: str, score: int, reason: str, blockers: list[str]) -> None:
        self._exec("INSERT OR REPLACE INTO matches(job_id,profile_id,score,reason,blockers,created_at) VALUES(?,?,?,?,?,?)",
                   (job_id, profile_id, score, reason, json.dumps(blockers, ensure_ascii=False), iso()))

    def matches_for(self, job_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM matches WHERE job_id=? ORDER BY score DESC", (job_id,))
        return [{**dict(r), "blockers": json.loads(r["blockers"] or "[]")} for r in rows]

    def pending_notifications(self, threshold: int, limit: int) -> list[dict]:
        """Meilleure correspondance (sans blocage) par annonce, pas encore notifiée."""
        rows = self._all(
            """
            SELECT m.job_id, m.profile_id, MAX(m.score) AS score
            FROM matches m
            LEFT JOIN notifications n ON n.job_id = m.job_id
            WHERE n.job_id IS NULL AND m.score >= ? AND m.blockers = '[]'
            GROUP BY m.job_id
            ORDER BY score DESC
            LIMIT ?
            """,
            (threshold, limit),
        )
        return [dict(r) for r in rows]

    def mark_notified(self, job_id: str, message_id: str | None, profile_id: str, score: int) -> None:
        self._exec("INSERT OR REPLACE INTO notifications(job_id,sent_at,message_id,best_profile,best_score) VALUES(?,?,?,?,?)",
                   (job_id, iso(), message_id, profile_id, score))

    def reset_unsent_notifications(self) -> int:
        """Oublie les notifications sans message Telegram (dry-run, débordement) pour les renvoyer."""
        return self._exec("DELETE FROM notifications WHERE message_id IS NULL").rowcount

    def top_matches(self, profile_id: str | None = None, days: int = 7, limit: int = 10) -> list[dict]:
        since = iso(now() - timedelta(days=days))
        sql = ("SELECT m.*, j.title, j.company, j.location, j.url FROM matches m JOIN jobs j ON j.id=m.job_id "
               "WHERE m.created_at >= ? AND m.blockers='[]'")
        params: list[Any] = [since]
        if profile_id:
            sql += " AND m.profile_id=?"
            params.append(profile_id)
        sql += " ORDER BY m.score DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._all(sql, params)]

    # ------------------------------------------------------------------ feedback
    def add_feedback(self, job_id: str, action: str) -> None:
        self._exec("INSERT INTO feedback(job_id,action,created_at) VALUES(?,?,?)", (job_id, action, iso()))

    def feedback_examples(self, action: str, limit: int = 12) -> list[dict]:
        rows = self._all(
            "SELECT j.title, j.company, j.location FROM feedback f JOIN jobs j ON j.id=f.job_id "
            "WHERE f.action=? ORDER BY f.created_at DESC LIMIT ?", (action, limit))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ caches
    def email_seen(self, key: str) -> bool:
        return self._one("SELECT 1 FROM seen_emails WHERE message_key=?", (key,)) is not None

    def mark_email_seen(self, key: str) -> None:
        self._exec("INSERT OR IGNORE INTO seen_emails(message_key,seen_at) VALUES(?,?)", (key, iso()))

    def page_hash(self, source_id: str) -> str | None:
        row = self._one("SELECT content_hash FROM page_cache WHERE source_id=?", (source_id,))
        return row["content_hash"] if row else None

    def set_page_hash(self, source_id: str, content_hash: str) -> None:
        self._exec("INSERT OR REPLACE INTO page_cache(source_id,content_hash,fetched_at) VALUES(?,?,?)",
                   (source_id, content_hash, iso()))

    # ------------------------------------------------------------------ runs & stats
    def start_run(self, run_id: str) -> None:
        self._exec("INSERT OR REPLACE INTO runs(id,started_at) VALUES(?,?)", (run_id, iso()))

    def finish_run(self, run_id: str, stats: dict) -> None:
        self._exec("UPDATE runs SET finished_at=?, stats=? WHERE id=?", (iso(), json.dumps(stats, ensure_ascii=False), run_id))

    def stats(self, days: int = 7) -> dict:
        since = iso(now() - timedelta(days=days))
        one = lambda sql, p=(): (self._one(sql, p) or [0])[0]  # noqa: E731
        per_profile = {
            r["profile_id"]: {"matches": r["n"], "avg": round(r["avg"] or 0)}
            for r in self._all(
                "SELECT profile_id, COUNT(*) n, AVG(score) avg FROM matches WHERE created_at>=? AND blockers='[]' "
                "GROUP BY profile_id", (since,))
        }
        return {
            "days": days,
            "jobs_seen": one("SELECT COUNT(*) FROM jobs WHERE first_seen>=?", (since,)),
            "analyzed": one("SELECT COUNT(*) FROM analyses WHERE created_at>=?", (since,)),
            "notified": one("SELECT COUNT(*) FROM notifications WHERE sent_at>=?", (since,)),
            "liked": one("SELECT COUNT(*) FROM feedback WHERE action='like' AND created_at>=?", (since,)),
            "applied": one("SELECT COUNT(*) FROM feedback WHERE action='applied' AND created_at>=?", (since,)),
            "per_profile": per_profile,
            "sources_enabled": one("SELECT COUNT(*) FROM sources WHERE enabled=1"),
        }

"""Local transcript persistence. The caller must supply a trusted owner identity.

Not an authentication or speaker-recognition API. No audio or embeddings stored.
Use a dedicated private directory outside the source tree. No implicit global
owner: unidentified sessions must not be assigned to an authenticated user.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3
import re
import unicodedata
from uuid import uuid4

MAX_TEXT = 32768
MAX_RESULTS = 500
MAX_MEMORY_TOPIC = 160
MAX_MEMORY_VALUE = 1600
MAX_MEMORIES = 1000
MEMORY_KINDS = frozenset({"note", "preference", "decision", "intention", "question", "claim"})


def _topic(value):
    if not isinstance(value, str) or "\x00" in value or len(value) > MAX_MEMORY_TOPIC:
        raise ValueError("invalid memory topic")
    topic = " ".join(unicodedata.normalize("NFC", value).split())
    key = topic.casefold()
    if not topic or len(key) > MAX_MEMORY_TOPIC:
        raise ValueError("invalid memory topic")
    return topic, key


def _version(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{32}", value) is None:
        raise ValueError("invalid memory version")
    return value


_STATUSES = frozenset({"completed", "failed", "cancelled", "incomplete"})
_SPEAKER_SOURCES = frozenset({"unknown", "self_declared", "verified_profile", "corrected"})


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
        raise ValueError("invalid identity")
    return value


def _text(value: str) -> str:
    if not isinstance(value, str) or len(value) > MAX_TEXT or "\x00" in value:
        raise ValueError("invalid transcript text")
    return value


def _utc(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class ConversationMemory:
    """Small SQLite store. Each public operation requires an owner scope."""

    def __init__(self, path: Path):
        self.path = Path(path)
        # Caller provisions the private directory; do not silently chmod a
        # shared directory or follow an existing database symlink.
        parent = self.path.parent
        if not parent.is_dir() or parent.is_symlink() or parent.stat().st_mode & 0o077:
            raise ValueError("database directory must be private")
        if parent.stat().st_uid != os.getuid():
            raise ValueError("database directory must be owned by current user")
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
        fd = os.open(self.path, flags, 0o600)
        try:
            import stat
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("database must be a private regular file")
        finally:
            os.close(fd)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS turns (
                    owner TEXT NOT NULL, turn_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL, occurred_at TEXT NOT NULL,
                    input_text TEXT NOT NULL, response_text TEXT,
                    status TEXT NOT NULL, pipeline_id TEXT, processed_locally INTEGER,
                    speaker_ref TEXT,
                    speaker_source TEXT NOT NULL DEFAULT 'unknown',
                    PRIMARY KEY(owner, turn_id)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(turns)")}
            if "pipeline_id" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN pipeline_id TEXT")
            if "processed_locally" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN processed_locally INTEGER")
            db.execute("CREATE INDEX IF NOT EXISTS turns_owner_time ON turns(owner, occurred_at, turn_id)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS personal_memory (
                    owner TEXT NOT NULL, topic_key TEXT NOT NULL, topic TEXT NOT NULL,
                    value TEXT NOT NULL, kind TEXT NOT NULL, source_turn_id TEXT,
                    version TEXT NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner, topic_key),
                    FOREIGN KEY(owner, source_turn_id) REFERENCES turns(owner, turn_id) ON DELETE CASCADE
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS personal_memory_source ON personal_memory(owner, source_turn_id)")
            # Old releases do not enable foreign_keys on connections. Keep
            # linked-memory deletion effective even after a software rollback.
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS turns_delete_personal_memory
                AFTER DELETE ON turns BEGIN
                    DELETE FROM personal_memory WHERE owner=OLD.owner AND source_turn_id=OLD.turn_id;
                END
            """)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.create_function("nabu_casefold", 1, str.casefold, deterministic=True)
            db.create_function("nabu_memory_fold", 1,
                               lambda value: unicodedata.normalize("NFC", value).casefold(),
                               deterministic=True)
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            with db:
                yield db
        finally:
            db.close()

    def record(self, *, owner: str, turn_id: str, conversation_id: str,
               occurred_at: datetime, input_text: str,
               response_text: str | None, status: str, pipeline_id: str | None = None,
               processed_locally: bool | None = None) -> bool:
        """Insert a terminal turn once; divergent replay is an error."""
        owner, turn_id, conversation_id = map(_identifier, (owner, turn_id, conversation_id))
        occurred_at = _utc(occurred_at)
        input_text = _text(input_text)
        if response_text is not None:
            response_text = _text(response_text)
        if status not in _STATUSES or (status == "completed" and response_text is None):
            raise ValueError("invalid terminal status or missing response")
        if pipeline_id is not None:
            pipeline_id = _identifier(pipeline_id)
        if processed_locally is not None and type(processed_locally) is not bool:
            raise ValueError("invalid processed_locally provenance")
        values = (owner, turn_id, conversation_id, occurred_at, input_text, response_text, status,
                  pipeline_id, processed_locally)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT owner,turn_id,conversation_id,occurred_at,input_text,response_text,status,pipeline_id,processed_locally "
                "FROM turns WHERE owner=? AND turn_id=?", (owner, turn_id)
            ).fetchone()
            if row is not None:
                if tuple(row) != values:
                    raise ValueError("conflicting turn replay")
                return False
            db.execute(
                "INSERT INTO turns(owner,turn_id,conversation_id,occurred_at,input_text,response_text,status,pipeline_id,processed_locally) "
                "VALUES(?,?,?,?,?,?,?,?,?)", values
            )
            return True

    def search(self, *, owner: str, start: datetime, end: datetime,
               text: str = "", limit: int = 100, speaker_ref: str | None = None,
               speaker_source: str | None = None) -> list[dict]:
        """Chronological results in a half-open interval; literal text search."""
        owner = _identifier(owner)
        start, end = _utc(start), _utc(end)
        text = _text(text)
        if speaker_ref is not None:
            speaker_ref = _identifier(speaker_ref)
        if speaker_source is not None and (not isinstance(speaker_source, str)
                                           or speaker_source not in _SPEAKER_SOURCES):
            raise ValueError("invalid speaker source")
        if start >= end or type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
            raise ValueError("invalid time window or result limit")
        with self._connection() as db:
            rows = db.execute(
                "SELECT turn_id,conversation_id,occurred_at,input_text,response_text,status,"
                "pipeline_id,processed_locally,speaker_ref,speaker_source FROM turns WHERE owner=? AND occurred_at>=? "
                "AND occurred_at<? AND (? IS NULL OR speaker_ref=?) "
                "AND (? IS NULL OR speaker_source=?) "
                "AND (?='' OR instr(nabu_casefold(input_text),nabu_casefold(?))>0 "
                "OR instr(nabu_casefold(coalesce(response_text,'')),nabu_casefold(?))>0) "
                "ORDER BY occurred_at,turn_id LIMIT ?",
                (owner, start, end, speaker_ref, speaker_ref, speaker_source,
                 speaker_source, text, text, text, limit)
            ).fetchall()
            result = [dict(row) for row in rows]
            for row in result:
                if row["processed_locally"] is not None:
                    row["processed_locally"] = bool(row["processed_locally"])
            return result

    def briefing_rows(self, *, owner: str, start: datetime, end: datetime,
                      limit: int = 100) -> tuple[int, list[dict]]:
        """Exact scoped count and latest bounded excerpts from one read snapshot."""
        owner = _identifier(owner)
        start, end = _utc(start), _utc(end)
        if start >= end or type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
            raise ValueError("invalid time window or result limit")
        with self._connection() as db:
            db.execute("BEGIN")
            scope = (owner, start, end)
            total = db.execute(
                "SELECT count(*) FROM turns WHERE owner=? AND occurred_at>=? AND occurred_at<?",
                scope,
            ).fetchone()[0]
            rows = db.execute(
                "SELECT turn_id,conversation_id,occurred_at,input_text,response_text,status,"
                "speaker_ref,speaker_source FROM turns WHERE owner=? AND occurred_at>=? AND occurred_at<? "
                "ORDER BY occurred_at DESC,turn_id DESC LIMIT ?",
                (*scope, limit),
            ).fetchall()
            return total, [dict(row) for row in reversed(rows)]

    def assign_speaker(self, *, owner: str, turn_id: str,
                       speaker_ref: str | None, source: str) -> bool:
        """Metadata only. Caller owns consent, profile verification and access control."""
        owner, turn_id = map(_identifier, (owner, turn_id))
        if source not in _SPEAKER_SOURCES or (source == "unknown") != (speaker_ref is None):
            raise ValueError("invalid speaker attribution")
        if speaker_ref is not None:
            speaker_ref = _identifier(speaker_ref)
        with self._connection() as db:
            return db.execute(
                "UPDATE turns SET speaker_ref=?,speaker_source=? WHERE owner=? AND turn_id=?",
                (speaker_ref, source, owner, turn_id)
            ).rowcount == 1

    def delete_turn(self, *, owner: str, turn_id: str) -> bool:
        """Delete a turn within its owner scope. External backups are separate."""
        owner, turn_id = map(_identifier, (owner, turn_id))
        with self._connection() as db:
            return db.execute("DELETE FROM turns WHERE owner=? AND turn_id=?",
                              (owner, turn_id)).rowcount == 1

    def save_memory(self, *, owner: str, topic: str, value: str, kind: str,
                    expected_version: str | None, source_turn_id: str | None = None) -> dict | None:
        """Explicit owner assertion, never a model-inferred fact. Compare-and-swap."""
        owner = _identifier(owner)
        topic, key = _topic(topic)
        value = _text(value).strip()
        if (not value or len(value) > MAX_MEMORY_VALUE
                or not isinstance(kind, str) or kind not in MEMORY_KINDS):
            raise ValueError("invalid memory value or kind")
        if expected_version is not None:
            _version(expected_version)
        if source_turn_id is not None:
            source_turn_id = _identifier(source_turn_id)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if source_turn_id is not None and db.execute(
                    "SELECT 1 FROM turns WHERE owner=? AND turn_id=? AND status='completed'",
                    (owner, source_turn_id)).fetchone() is None:
                raise ValueError("invalid source turn")
            old = db.execute("SELECT version FROM personal_memory WHERE owner=? AND topic_key=?",
                             (owner, key)).fetchone()
            if (old["version"] if old else None) != expected_version:
                return None
            if old is None and db.execute(
                    "SELECT count(*) FROM personal_memory WHERE owner=?", (owner,)
                    ).fetchone()[0] >= MAX_MEMORIES:
                raise ValueError("personal memory capacity reached")
            version = uuid4().hex
            updated_at = _utc(datetime.now(timezone.utc))
            db.execute("""
                INSERT INTO personal_memory
                    (owner,topic_key,topic,value,kind,source_turn_id,version,updated_at)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(owner,topic_key) DO UPDATE SET
                    topic=excluded.topic,value=excluded.value,kind=excluded.kind,
                    source_turn_id=excluded.source_turn_id,version=excluded.version,
                    updated_at=excluded.updated_at
            """, (owner, key, topic, value, kind, source_turn_id, version, updated_at))
            return {"topic": topic, "value": value, "kind": kind, "version": version,
                    "source_turn_id": source_turn_id, "updated_at": updated_at,
                    "provenance": "owner_assertion"}

    def get_memory(self, *, owner: str, topic: str) -> dict | None:
        owner = _identifier(owner)
        _, key = _topic(topic)
        with self._connection() as db:
            row = db.execute(
                "SELECT topic,value,kind,source_turn_id,version,updated_at "
                "FROM personal_memory WHERE owner=? AND topic_key=?", (owner, key)).fetchone()
            return dict(row, provenance="owner_assertion") if row else None

    def search_memories(self, *, owner: str, text: str = "", limit: int = 20) -> list[dict]:
        owner = _identifier(owner)
        text = _text(text)
        if len(text) > MAX_MEMORY_TOPIC or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid memory search")
        with self._connection() as db:
            rows = db.execute(
                "SELECT topic,value,kind,source_turn_id,version,updated_at FROM personal_memory "
                "WHERE owner=? AND (?='' OR instr(nabu_memory_fold(topic),nabu_memory_fold(?))>0 "
                "OR instr(nabu_memory_fold(value),nabu_memory_fold(?))>0) "
                "ORDER BY updated_at DESC,topic_key LIMIT ?",
                (owner, text, text, text, limit)).fetchall()
            return [dict(row, provenance="owner_assertion") for row in rows]

    def forget_named_memory(self, *, owner: str, topic: str) -> str:
        """Delete one explicitly named memory, never a partial/fuzzy match.

        Resolve spoken space/hyphen/underscore variants inside the same
        write transaction. Even an exact key must not hide an ambiguous
        equivalent topic. No model or caller needs to relay a row version.
        """
        owner = _identifier(owner)
        _, key = _topic(topic)

        def spoken_key(value):
            return re.sub(r"[-_\s]+", " ", value).strip()

        requested = spoken_key(key)
        if not requested:
            raise ValueError("invalid named memory topic")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT topic_key,version FROM personal_memory WHERE owner=?",
                (owner,)).fetchall()
            matches = [row for row in rows if spoken_key(row["topic_key"]) == requested]
            if not matches:
                return "missing"
            if len(matches) != 1:
                return "ambiguous"
            row = matches[0]
            deleted = db.execute(
                "DELETE FROM personal_memory WHERE owner=? AND topic_key=? AND version=?",
                (owner, row["topic_key"], row["version"])).rowcount
            return "deleted" if deleted == 1 else "conflict"

    def delete_memory(self, *, owner: str, topic: str, expected_version: str) -> bool:
        owner = _identifier(owner)
        _, key = _topic(topic)
        _version(expected_version)
        with self._connection() as db:
            return db.execute(
                "DELETE FROM personal_memory WHERE owner=? AND topic_key=? AND version=?",
                (owner, key, expected_version)).rowcount == 1

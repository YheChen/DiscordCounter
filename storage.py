"""SQLite storage for tracked words and per-member counts."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    guild_id   INTEGER NOT NULL,
    word       TEXT    NOT NULL,
    whole_word INTEGER NOT NULL DEFAULT 1,
    -- Snowflake of the moment tracking started. Live counting covers messages
    -- after it; /track backfill covers the ones before it.
    since_id   INTEGER NOT NULL,
    backfilled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, word)
);

CREATE TABLE IF NOT EXISTS counts (
    guild_id INTEGER NOT NULL,
    word     TEXT    NOT NULL,
    user_id  INTEGER NOT NULL,
    count    INTEGER NOT NULL,
    PRIMARY KEY (guild_id, word, user_id)
);

CREATE INDEX IF NOT EXISTS counts_by_rank ON counts (guild_id, word, count DESC);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_UPSERT = """
INSERT INTO counts (guild_id, word, user_id, count) VALUES (?, ?, ?, ?)
ON CONFLICT (guild_id, word, user_id) DO UPDATE SET count = count + excluded.count
"""


@dataclass(frozen=True)
class TrackedWord:
    guild_id: int
    word: str
    whole_word: bool
    since_id: int
    backfilled: bool


class Store:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # Tracked words

    def add_word(self, guild_id: int, word: str, *, whole_word: bool, since_id: int) -> bool:
        """Start tracking a word. False if the server already tracks it."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO words (guild_id, word, whole_word, since_id) VALUES (?, ?, ?, ?)",
                (guild_id, word, whole_word, since_id),
            )
        return cur.rowcount == 1

    def remove_word(self, guild_id: int, word: str) -> bool:
        """Stop tracking a word and delete its counts. False if it wasn't tracked."""
        with self.db:
            cur = self.db.execute("DELETE FROM words WHERE guild_id = ? AND word = ?", (guild_id, word))
            self.db.execute("DELETE FROM counts WHERE guild_id = ? AND word = ?", (guild_id, word))
        return cur.rowcount == 1

    def words(self, guild_id: int | None = None) -> list[TrackedWord]:
        """Tracked words for one server, or for every server."""
        sql = "SELECT guild_id, word, whole_word, since_id, backfilled FROM words"
        params: tuple[int, ...] = ()
        if guild_id is not None:
            sql += " WHERE guild_id = ?"
            params = (guild_id,)
        rows = self.db.execute(sql + " ORDER BY guild_id, word", params)
        return [TrackedWord(g, w, bool(whole), since, bool(done)) for g, w, whole, since, done in rows]

    # Counts

    def add_counts(self, guild_id: int, user_id: int, hits: Mapping[str, int]) -> None:
        """Add {word: occurrences} to a member's totals."""
        with self.db:
            self.db.executemany(_UPSERT, [(guild_id, word, user_id, n) for word, n in hits.items()])

    def count(self, guild_id: int, word: str, user_id: int) -> int:
        row = self.db.execute(
            "SELECT count FROM counts WHERE guild_id = ? AND word = ? AND user_id = ?",
            (guild_id, word, user_id),
        ).fetchone()
        return row[0] if row else 0

    def user_counts(self, guild_id: int, user_id: int) -> dict[str, int]:
        """A member's count for every word the server tracks, zeros included."""
        rows = self.db.execute(
            """
            SELECT w.word, COALESCE(c.count, 0) FROM words w
            LEFT JOIN counts c ON c.guild_id = w.guild_id AND c.word = w.word AND c.user_id = ?
            WHERE w.guild_id = ?
            ORDER BY w.word
            """,
            (user_id, guild_id),
        )
        return dict(rows.fetchall())

    def leaderboard(self, guild_id: int, word: str, limit: int = 10) -> list[tuple[int, int]]:
        """[(user_id, count)], highest first, ties ordered by user id."""
        rows = self.db.execute(
            "SELECT user_id, count FROM counts WHERE guild_id = ? AND word = ? "
            "ORDER BY count DESC, user_id LIMIT ?",
            (guild_id, word, limit),
        )
        return rows.fetchall()

    def rank(self, guild_id: int, word: str, user_id: int) -> int | None:
        """1-based rank where ties share a rank, or None if the member has no count."""
        mine = self.count(guild_id, word, user_id)
        if not mine:
            return None
        (ahead,) = self.db.execute(
            "SELECT COUNT(*) FROM counts WHERE guild_id = ? AND word = ? AND count > ?",
            (guild_id, word, mine),
        ).fetchone()
        return ahead + 1

    def totals(self, guild_id: int, word: str) -> tuple[int, int]:
        """(total uses, number of members who used the word)."""
        total, people = self.db.execute(
            "SELECT COALESCE(SUM(count), 0), COUNT(*) FROM counts WHERE guild_id = ? AND word = ?",
            (guild_id, word),
        ).fetchone()
        return total, people

    def reset(self, guild_id: int, word: str, user_id: int) -> bool:
        """Zero one member's count for a word. False if they had none."""
        with self.db:
            cur = self.db.execute(
                "DELETE FROM counts WHERE guild_id = ? AND word = ? AND user_id = ?",
                (guild_id, word, user_id),
            )
        return cur.rowcount == 1

    def finish_backfill(
        self,
        guild_id: int,
        since_ids: Mapping[str, int],
        found: Mapping[tuple[str, int], int],
    ) -> list[str]:
        """Atomically add counts found in message history and mark those words backfilled.

        since_ids maps each scanned word to the since_id it was scanned up to.
        A word that was removed, re-added or already backfilled while the scan
        ran is skipped, so history is never counted twice. Returns the words
        that were applied.
        """
        with self.db:
            applied = []
            for word, since_id in since_ids.items():
                cur = self.db.execute(
                    "UPDATE words SET backfilled = 1 "
                    "WHERE guild_id = ? AND word = ? AND since_id = ? AND backfilled = 0",
                    (guild_id, word, since_id),
                )
                if cur.rowcount:
                    applied.append(word)
            self.db.executemany(
                _UPSERT,
                [(guild_id, word, user_id, n) for (word, user_id), n in found.items() if n and word in applied],
            )
        return applied

    # Bookkeeping

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

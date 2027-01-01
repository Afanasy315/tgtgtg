import asyncio
import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

from .sources import Post, Profile


class Archive:
    """A separate starting point for each account and a durable notification queue."""

    def __init__(self, path: str | Path, chat_id: int | None = None, *, media_dir=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS starts (
                profile TEXT PRIMARY KEY, created_at INTEGER NOT NULL, post_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS posts (
                seq INTEGER PRIMARY KEY, profile TEXT NOT NULL, post_id TEXT NOT NULL,
                payload TEXT NOT NULL, notify_chat INTEGER, retry_at INTEGER DEFAULT 0,
                attempts INTEGER DEFAULT 0, UNIQUE(profile, post_id)
            );
            CREATE INDEX IF NOT EXISTS pending ON posts(notify_chat, retry_at);
            CREATE TABLE IF NOT EXISTS photo_jobs (
                seq INTEGER PRIMARY KEY, attempts INTEGER DEFAULT 0, retry_at INTEGER DEFAULT 0
            );
        """)
        self.chat_id = chat_id
        self.media_dir = media_dir
        self.changed = asyncio.Event()
        self.failure = None

    def _wake(self):
        self.changed.set()
        self.changed = asyncio.Event()

    async def wait_for_change(self, timeout):
        # wait_for can swallow a concurrent cancellation on Python 3.10.
        waiter = asyncio.create_task(self.changed.wait())
        try:
            done, _ = await asyncio.wait([waiter], timeout=timeout)
            return bool(done)
        finally:
            waiter.cancel()

    def reader_stopped(self, task):
        # Surface fatal reader failures (e.g. disk full) to consumers waiting for a post.
        if not task.cancelled() and task.exception() is not None:
            self.failure = task.exception()
            self._wake()

    def record(self, profile: Profile, posts: list[Post], *, stream=False) -> int:
        key = str(profile)
        start = self.db.execute(
            "SELECT created_at, post_id FROM starts WHERE profile=?", (key,)
        ).fetchone()
        with self.db:
            if start is None and not stream:
                # Pinned posts may come first. Only the first successful read sets the boundary.
                stamp, post_id = max((p.order for p in posts), default=(int(time.time()), 0))
                self.db.execute("INSERT INTO starts VALUES (?, ?, ?)", (key, stamp, str(post_id)))
                return 0
            inserted = 0
            for post in sorted(posts, key=lambda p: p.order):
                if start and post.order <= (start[0], int(start[1])):
                    continue
                result = self.db.execute(
                    """INSERT INTO posts(profile, post_id, payload, notify_chat)
                       VALUES (?, ?, ?, ?) ON CONFLICT(profile, post_id) DO NOTHING""",
                    (key, post.id, json.dumps(asdict(post), ensure_ascii=False), self.chat_id)
                )
                inserted += result.rowcount
                if result.rowcount and self.media_dir and (post.images or post.photos_pending):
                    self.db.execute("INSERT INTO photo_jobs(seq) VALUES (?)", (result.lastrowid,))
        if inserted:
            self._wake()
        return inserted

    @property
    def cursor(self) -> int:
        # A subscriber must not advance past a post still awaiting its first download.
        return self.db.execute("""
            SELECT COALESCE((SELECT MIN(seq)-1 FROM photo_jobs WHERE attempts=0),
                            (SELECT MAX(seq) FROM posts), 0)
        """).fetchone()[0]

    def next_photos(self):
        row = self.db.execute("""
            SELECT seq, payload, photo_jobs.attempts FROM photo_jobs JOIN posts USING(seq)
            WHERE photo_jobs.retry_at <= ? ORDER BY photo_jobs.retry_at, seq LIMIT 1
        """, (int(time.time()),)).fetchone()
        if row:
            return self._post(*row[:2]), row[2]

    def finish_photos(self, post: Post, delay: int):
        with self.db:
            self.db.execute("UPDATE posts SET payload=? WHERE seq=?",
                            (json.dumps(asdict(post), ensure_ascii=False), post.seq))
            if post.photos_pending:
                self.db.execute("UPDATE photo_jobs SET retry_at=?, attempts=attempts+1 WHERE seq=?",
                                (int(time.time()) + delay, post.seq))
            else:
                self.db.execute("DELETE FROM photo_jobs WHERE seq=?", (post.seq,))
        self._wake()

    @staticmethod
    def _post(seq, payload):
        return Post(**{**json.loads(payload), "seq": seq})

    def history(self, after: int = 0) -> list[Post]:
        if self.failure:
            raise self.failure
        rows = self.db.execute(
            "SELECT seq, payload FROM posts WHERE seq > ? AND seq <= ? ORDER BY seq LIMIT 100",
            (after, self.cursor)
        )
        return [self._post(*row) for row in rows]

    async def events(self, after: int | None = None):
        if after is None:
            after = self.cursor
        while True:
            batch = self.history(after)
            if not batch:
                await self.changed.wait()
            for post in batch:
                after = post.seq
                yield post

    def pending(self):
        row = self.db.execute(
            """SELECT seq, payload, attempts FROM posts WHERE notify_chat=? AND retry_at<=?
               AND seq<=? ORDER BY seq LIMIT 1""", (self.chat_id, int(time.time()), self.cursor)
        ).fetchone()
        if row:
            return self._post(*row[:2]), row[2]

    def delivered(self, seq):
        with self.db:
            self.db.execute("UPDATE posts SET notify_chat=NULL WHERE seq=?", (seq,))

    def retry(self, seq, delay):
        with self.db:
            self.db.execute("UPDATE posts SET attempts=attempts+1, retry_at=? WHERE seq=?",
                            (int(time.time()) + delay, seq))

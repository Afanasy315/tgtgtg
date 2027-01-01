"""Subscribe to public X and Instagram posts with an async Python iterator."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp

from .archive import Archive
from .photos import DEFAULT_MEDIA, photo_worker
from .sources import Post, Profile, SourceError, fetch, latest
from .xstream import stream_x

__all__ = ["Post", "Profile", "SourceError", "latest", "monitor", "watch"]
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "socialwatch.sqlite3"
log = logging.getLogger(__name__)


def profiles(x, instagram) -> list[Profile]:
    result = []
    for platform, handles in (("x", x), ("instagram", instagram)):
        if isinstance(handles, str):
            handles = [handles]
        result.extend(Profile(platform, name) for name in handles)
    if not result:
        raise ValueError("Укажите хотя бы один профиль через --x или --instagram.")
    return list(dict.fromkeys(result))


async def poll(session, profile, archive, interval):
    failures = 0
    first = True
    while True:
        try:
            posts = await fetch(session, profile)
        except (SourceError, aiohttp.ClientError, asyncio.TimeoutError, UnicodeError) as exc:
            failures = min(failures + 1, 8)
            wait = max(interval, min(2 ** failures * 15, 1800), getattr(exc, "retry_after", 0))
            log.warning("%s недоступен (%s). Следующая проверка через %d с.", profile,
                        exc if isinstance(exc, SourceError) else type(exc).__name__, wait)
        else:
            added = archive.record(profile, posts)
            if first or failures or added:
                log.info("%s · в ленте %d · новых %d", profile, len(posts), added)
            first = False
            failures = 0
            wait = interval
        await asyncio.sleep(wait)


@asynccontextmanager
async def monitor(*, x=(), instagram=(), interval: int = 60, db=DEFAULT_DB,
                  x_token: str | None = None, chat_id: int | None = None, media_dir=None):
    """Start readers, yield the SQLite archive with history() and events(), then stop them."""
    accounts = profiles(x, instagram)
    if interval < 1:
        raise ValueError("Интервал должен быть не меньше одной секунды.")
    names = {p.username for p in accounts if p.platform == "x"}
    if x_token and not names:
        raise ValueError("Для потока X нужен профиль --x.")
    folder = media_dir or (DEFAULT_MEDIA if str(db) == ":memory:" else Path(db).with_name(Path(db).stem + "_media"))
    archive = Archive(db, chat_id, media_dir=folder)
    try:
        async with aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar()) as session:
            tasks = [asyncio.create_task(poll(session, p, archive, interval)) for p in accounts]
            tasks.append(asyncio.create_task(photo_worker(session, archive)))
            if x_token:
                tasks.append(asyncio.create_task(stream_x(session, names, x_token, archive)))
            for task in tasks:
                task.add_done_callback(archive.reader_stopped)
            try:
                yield archive
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        archive.db.close()


async def watch(*, x=(), instagram=(), interval: int = 60, db=DEFAULT_DB, x_token=None, media_dir=None):
    """Yield only new posts. Pass a handle, a URL, or a list for each platform."""
    async with monitor(x=x, instagram=instagram, interval=interval, db=db, x_token=x_token,
                       media_dir=media_dir) as archive:
        async for post in archive.events():
            yield post

"""Local photo albums for posts. Only platform CDN URLs can be downloaded."""

import asyncio
import logging
import re
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

import aiohttp
from yarl import URL

from .sources import Post, Profile, SourceError, check_response, instagram_data, instagram_photos

DEFAULT_MEDIA = Path(__file__).resolve().parent.parent / "data" / "socialwatch_media"
MAX_BYTES = 32 * 1024 * 1024
TIMEOUT = aiohttp.ClientTimeout(total=25)
PHOTO_ERRORS = (SourceError, aiohttp.ClientError, asyncio.TimeoutError, OSError,
                ValueError, TypeError, KeyError, AttributeError)
log = logging.getLogger(__name__)


def photo_url(platform: str, raw: str) -> URL:
    # Keep signed Instagram query parameters byte-for-byte intact.
    url = URL(raw, encoded=True)
    host = url.raw_host or ""
    allowed = host == "pbs.twimg.com" if platform == "x" else host.endswith((".cdninstagram.com", ".fbcdn.net"))
    if not allowed or url.scheme != "https" or url.port != 443 or url.user is not None:
        raise SourceError("Пост содержит недопустимый адрес фото.")
    return url


def image_format(path: Path) -> str:
    with path.open("rb") as f:
        head = f.read(12)
        if len(head) == 12:
            size = f.seek(-12, 2) + 12
            tail = f.read()
            if head.startswith(b"\xff\xd8\xff") and tail.endswith(b"\xff\xd9"):
                return "jpg"
            if head.startswith(b"\x89PNG\r\n\x1a\n") and tail[4:8] == b"IEND":
                return "png"
            if head[:4] == b"RIFF" and head[8:] == b"WEBP" and int.from_bytes(head[4:8], "little") + 8 == size:
                return "webp"
    raise SourceError("Неполная фотография или неизвестный формат.")


async def download(session, url: URL, base: Path) -> str:
    for ext in ("jpg", "png", "webp"):
        existing = base.with_suffix("." + ext)
        if existing.is_file() and not existing.is_symlink():
            try:
                if image_format(existing) == ext:
                    return str(existing)
            except SourceError:
                pass

    async with session.get(url, timeout=TIMEOUT, allow_redirects=False) as response:
        check_response(response)
        if (response.content_length or 0) > MAX_BYTES:
            raise SourceError("Фото больше 32 МиБ.")
        base.parent.mkdir(parents=True, exist_ok=True)
        file = NamedTemporaryFile(dir=base.parent, suffix=".part", delete=False)
        temp = Path(file.name)
        try:
            with file as f:
                async for chunk in response.content.iter_chunked(65536):
                    if f.tell() + len(chunk) > MAX_BYTES:
                        raise SourceError("Фото больше 32 МиБ.")
                    f.write(chunk)
            target = base.with_suffix("." + image_format(temp))
            temp.replace(target)
            return str(target)
        finally:
            temp.unlink(missing_ok=True)


async def save_one(session, platform, raw, base):
    url = photo_url(platform, raw)
    # X returns a display-sized URL in timelines. Its media CDN also serves the original.
    match = re.fullmatch(r"(/media/[A-Za-z0-9_-]+)\.(jpg|png|webp)", url.path)
    if platform == "x" and match:
        original = url.with_path(match[1]).with_query(format=match[2], name="orig")
        try:
            return await download(session, original, base)
        except SourceError as exc:
            if str(exc) not in ("HTTP 400", "HTTP 403", "HTTP 404"):
                raise
    return await download(session, url, base)


async def instagram_album(session, post):
    match = re.fullmatch(r"https://www\.instagram\.com/p/([A-Za-z0-9_-]+)/", post.url)
    if not match:
        raise SourceError("Некорректная ссылка на пост.")
    async with session.get(post.url + "embed/", timeout=TIMEOUT, allow_redirects=False) as response:
        check_response(response)
        media = instagram_data(await response.text())["gql_data"]["shortcode_media"]
    if str(media["id"]) != post.id or media["shortcode"] != match[1]:
        raise SourceError("Instagram вернул другой пост.")
    images, pending = instagram_photos(media)
    if pending:
        raise SourceError("Instagram не отдал все кадры карусели.")
    return images


async def save_photos(session, post: Post, root: str | Path) -> tuple[Post, int]:
    """Return a post with local paths in attachment order and the server's retry delay."""
    if not post.images and not post.photos_pending:
        return post, 0
    profile = Profile(post.platform, post.username)
    if not re.fullmatch(r"[0-9]{1,32}", post.id):
        raise SourceError("Неверный ID поста.")
    root = Path(root).resolve()
    folder = (root / profile.platform / profile.username / post.id).resolve()
    if not folder.is_relative_to(root):
        raise SourceError("Каталог фото вне архива.")

    retry_after = 0
    if post.platform == "instagram" and (post.photos_pending or len(post.images) > 1):
        try:
            urls = await instagram_album(session, post)
            if len(urls) >= len(post.images):
                post = replace(post, images=urls, photos_pending=False)
        except PHOTO_ERRORS as exc:
            log.warning("%s · %s · не удалось обновить карусель (%s)", profile, post.id, type(exc).__name__)
            retry_after = getattr(exc, "retry_after", 0)
            if not post.images:
                return post, retry_after

    limit = asyncio.Semaphore(4)

    async def one(number, raw):
        nonlocal retry_after
        async with limit:
            try:
                return await save_one(session, post.platform, raw, folder / f"{number:02d}")
            except PHOTO_ERRORS as exc:
                retry_after = max(retry_after, getattr(exc, "retry_after", 0))
                log.warning("%s · %s · фото %d не сохранено (%s)", profile, post.id, number,
                            exc if isinstance(exc, SourceError) else type(exc).__name__)
                return None

    paths = await asyncio.gather(*(one(i, url) for i, url in enumerate(post.images, 1)))
    return replace(post, image_paths=[p for p in paths if p], photos_pending=None in paths), retry_after


async def photo_worker(session, archive):
    while True:
        job = archive.next_photos()
        if job is None:
            await archive.wait_for_change(5)
            continue
        post, attempts = job
        updated, retry_after = await save_photos(session, post, archive.media_dir)
        delay = max(retry_after, min(30 * 2 ** min(attempts, 10), 21600))
        archive.finish_photos(updated, delay)

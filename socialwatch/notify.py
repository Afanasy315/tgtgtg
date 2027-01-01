"""Optional private Telegram alerts. No incoming bot polling and no channel posts."""

import asyncio
import logging
from pathlib import Path

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import FSInputFile

from .archive import Archive
from .sources import Post


async def send(bot, chat_id: int, post: Post):
    if chat_id <= 0:
        raise ValueError("Для личных сообщений нужен положительный ID пользователя.")
    name = "X" if post.platform == "x" else "Instagram"
    header = f"{name} · @{post.username}\n\n"
    footer = f"\n\n{post.url}"
    text = header + post.text + footer
    if post.images and len(text.encode("utf-16-le")) <= 2048:
        try:
            photo = post.images[0]
            if post.image_paths and Path(post.image_paths[0]).is_file():
                photo = FSInputFile(post.image_paths[0])
            await bot.send_photo(chat_id, photo=photo, caption=text)
            return
        except TelegramBadRequest:
            # An expiring CDN link may no longer be fetchable by Telegram.
            pass
    if len(text.encode("utf-16-le")) > 8192:
        space = 8192 - len((header + "…" + footer).encode("utf-16-le"))
        body = post.text.encode("utf-16-le")[:space].decode("utf-16-le", errors="ignore")
        text = header + body + "…" + footer
    await bot.send_message(chat_id, text)


async def notify(bot, archive: Archive):
    while True:
        item = archive.pending()
        if item is None:
            await archive.wait_for_change(2)
            continue
        post, attempts = item
        try:
            await send(bot, archive.chat_id, post)
        except (TelegramAPIError, asyncio.TimeoutError) as exc:
            delay = max(getattr(exc, "retry_after", 0), min(10 * 2 ** min(attempts, 8), 1800))
            archive.retry(post.seq, delay)
            logging.warning("Telegram · пост %d · %s · повтор через %d с",
                            post.seq, type(exc).__name__, delay)
            if isinstance(exc, TelegramRetryAfter):
                await asyncio.sleep(exc.retry_after)
        else:
            archive.delivered(post.seq)

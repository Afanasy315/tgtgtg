import argparse
import asyncio
import json
import logging
import os
import sqlite3
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path

import aiohttp
from dotenv import load_dotenv

from . import DEFAULT_DB, SourceError, latest, monitor, profiles
from .api import serve


def output(post):
    print(json.dumps(asdict(post), ensure_ascii=False), flush=True)


async def preview(profile, media_dir):
    try:
        post = await latest(profile.platform, profile.username, media_dir=media_dir)
    except (SourceError, aiohttp.ClientError, asyncio.TimeoutError, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
        if getattr(exc, "retry_after", 0):
            reason += f", пауза {exc.retry_after} с"
        logging.error("%s · %s", profile, reason)
        return False
    if post:
        output(post)
        return not post.photos_pending
    else:
        logging.info("%s · публикаций нет", profile)
    return True


async def print_events(archive, after):
    async for post in archive.events(after):
        output(post)


async def run(args):
    accounts = profiles(args.x, args.instagram)
    if args.latest:
        if args.telegram or args.api is not None or args.x_stream:
            raise ValueError("--latest только читает посты. Уберите --telegram, --api и --x-stream.")
        ok = await asyncio.gather(*(preview(p, args.media_dir) for p in accounts))
        return 0 if all(ok) else 1

    load_dotenv(Path(__file__).resolve().parent.parent / ".env.socialwatch", interpolate=False)
    token = os.getenv("X_BEARER_TOKEN", "").strip() if args.x_stream else None
    if args.x_stream and not token:
        raise ValueError("Для --x-stream укажите X_BEARER_TOKEN в .env.socialwatch.")
    if args.api is not None and not 1 <= args.api <= 65535:
        raise ValueError("Для --api укажите порт от 1 до 65535.")

    async with AsyncExitStack() as stack:
        chat_id = None
        if args.telegram:
            from aiogram import Bot
            from aiogram.utils.token import TokenValidationError

            from .notify import notify

            chat = os.getenv("SOCIALWATCH_CHAT_ID", "").strip()
            if not chat.isdecimal() or not 0 < int(chat) < 2**63:
                raise ValueError("В .env.socialwatch нужен личный числовой SOCIALWATCH_CHAT_ID.")
            chat_id = int(chat)
            try:
                bot = await stack.enter_async_context(Bot(os.getenv("SOCIALWATCH_BOT_TOKEN", "").strip()))
            except TokenValidationError:
                raise ValueError("Проверьте SOCIALWATCH_BOT_TOKEN в .env.socialwatch.") from None

        archive = await stack.enter_async_context(monitor(
            x=args.x, instagram=args.instagram, interval=args.interval, db=args.db,
            x_token=token, chat_id=chat_id, media_dir=args.media_dir,
        ))
        after = archive.cursor
        if args.api is not None:
            await stack.enter_async_context(serve(archive, args.api))
        logging.info("Слежу за %s. Опрос каждые %d с. Для остановки нажмите Ctrl+C.",
                     ", ".join(map(str, accounts)), args.interval)
        tasks = [print_events(archive, after)]
        if args.telegram:
            tasks.append(notify(bot, archive))
        await asyncio.gather(*tasks)


def main():
    parser = argparse.ArgumentParser(prog="python -m socialwatch",
                                     description="Получайте новые посты X и Instagram в формате JSON.")
    parser.add_argument("--x", action="extend", nargs="+", default=[], metavar="USER",
                        help="имена или ссылки на профили X / Twitter")
    parser.add_argument("--instagram", action="extend", nargs="+", default=[], metavar="USER",
                        help="имена или ссылки на профили Instagram")
    parser.add_argument("--latest", action="store_true", help="получить по одному посту, сохранить фото и выйти")
    parser.add_argument("--media-dir", type=Path, help="каталог для фото, по умолчанию data/socialwatch_media")
    parser.add_argument("--interval", type=int, default=60, help="секунды между проверками, по умолчанию 60")
    parser.add_argument("--api", type=int, metavar="PORT", help="включить локальные /posts и /events")
    parser.add_argument("--telegram", action="store_true", help="присылать уведомления в личку Telegram")
    parser.add_argument("--x-stream", action="store_true", help="дополнительно подключить платный X Filtered Stream")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="путь к архиву SQLite")
    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())

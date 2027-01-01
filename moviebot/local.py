"""Локальная загрузка и Telegram Bot API с одним токеном."""

import asyncio
import hashlib
import json
import logging
import re
import secrets
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace

import imageio_ffmpeg
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import BotCommand, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaVideo
from telethon import Button

from .bot import COMMANDS, DATA, PAGE, ROOT, MovieBot, video_attributes
from .media import MIB, MovieError, download, session

UPLOAD_LIMIT = 49_000_000
DOWNLOADS = ROOT / "downloads"


def markup(rows):
    if not rows:
        return None
    def convert(b):
        if hasattr(b.type, "data"):
            return InlineKeyboardButton(text=b.text, callback_data=b.type.data.decode())
        return InlineKeyboardButton(text=b.text, url=b.type.url)
    return InlineKeyboardMarkup(inline_keyboard=[[convert(b) for b in row] for row in rows])


class Reply:
    def __init__(self, message, *, new=False):
        self.raw = message
        self.id = message.message_id
        self.new = new

    async def edit(self, text, *, buttons=None, **kwargs):
        if self.new:
            self.raw = await self.raw.answer(text, reply_markup=markup(buttons))
            self.id = self.raw.message_id
            self.new = False
            return
        try:
            await self.raw.edit_text(text, reply_markup=markup(buttons))
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message:
                raise


class Access:
    """При пустом списке ID доступ даёт только одноразовая ссылка владельца."""

    def __init__(self, bot_id, allowed):
        self.allowed = set(allowed)
        self.owner = DATA / f"{bot_id}.owner"
        self.invite = DATA / f"{bot_id}.start"
        if not allowed:
            if self.owner.exists():
                self.allowed.add(int(self.owner.read_text().strip()))
            elif not self.invite.exists():
                with self.invite.open("x") as file:
                    file.write(secrets.token_urlsafe(24))

    def claim(self, uid, text):
        if self.allowed or not text.startswith("/start "):
            return False
        if not secrets.compare_digest(text[7:].strip().encode(), self.invite.read_bytes().strip()):
            return False
        with self.owner.open("x") as file:
            file.write(str(uid))
        self.allowed.add(uid)
        self.invite.unlink(missing_ok=True)
        return True


def output_path(menu):
    title = re.sub(r"[^\w .()—-]", "", menu.movie.name).strip(" .")[:88] or "Видео"
    stem = f"{title} — {menu.video.resolution}" if menu.video.height else title
    path = DOWNLOADS / (stem + ".mp4")
    index = 1
    while path.exists():
        index += 1
        path = DOWNLOADS / f"{stem} ({index}).mp4"
    return path


def saved_video(uid, menu, path=None):
    """Повторно используем только файлы, созданные ботом для этого пользователя."""
    key = hashlib.sha256(json.dumps([uid, menu.cache_key]).encode()).hexdigest()
    index = DOWNLOADS / ".moviebot-files.json"
    if index.is_symlink():
        return
    try:
        records = json.loads(index.read_text()) if index.exists() else {}
        if not isinstance(records, dict):
            return
        if path is None:
            name, identity = records[key]
            if not isinstance(name, str) or Path(name).name != name or not name.endswith(".mp4"):
                return
            target = DOWNLOADS / name
        else:
            target = path
        if target.is_symlink() or target.parent != DOWNLOADS or not target.is_file():
            return
        stat = target.stat()
        current = [stat.st_ino, stat.st_size, stat.st_mtime_ns]
        if path is None:
            return target if current == identity else None
        records.pop(key, None)
        records[key] = [path.name, current]
        with TemporaryDirectory(dir=DOWNLOADS) as folder:
            temp = Path(folder) / "index"
            temp.write_text(json.dumps(dict(list(records.items())[-256:]), ensure_ascii=False))
            temp.chmod(0o600)
            temp.replace(index)
    except (OSError, KeyError, TypeError, ValueError):
        return


def progress_text(menu, done, total, elapsed):
    percent = min(1, done / total)
    blocks = int(percent * 10)
    bar = "▰" * blocks + "▱" * (10 - blocks)
    remaining = round(elapsed * (total - done) / done) if done else 0
    eta = ""
    if remaining > 0:
        eta = f" · ещё ≈{remaining // 60} мин" if remaining >= 60 else f" · ещё ≈{remaining} с"
    return (f"🎬 {menu.movie.name}\n{menu.video.resolution}{eta}\n"
            f"{bar}  {percent:.0%}\n/cancel — остановить")


class LocalMovieBot(MovieBot):
    local = True
    help_text = (MovieBot.help_text + "\n\nФильм сохраняется целиком в папке downloads на компьютере. "
                 "Небольшие видео приходят в чат сразу. Для больших есть кнопка «Отправить видео частями».")

    async def send(self, uid, menu):
        async with self.slot:
            path = saved_video(uid, menu)
            reused = bool(path)
            if not path:
                await menu.show(f"🎬 {menu.movie.name}\nСкачиваю · {menu.video.quality}\n/cancel — остановить")
                started = last = monotonic()
                quality = menu.video.resolution

                async def progress(done, total):
                    nonlocal started, last, quality
                    if menu.video.resolution != quality:
                        quality = menu.video.resolution
                        started = last = monotonic()
                    if menu.video.parts and done == total:
                        with suppress(TelegramAPIError):
                            await menu.show(f"Объединяю части · {menu.movie.name}\n/cancel — остановить")
                        return
                    if total and monotonic() - last >= 7:
                        last = monotonic()
                        with suppress(TelegramAPIError):
                            await menu.show(progress_text(menu, done, total, last - started))

                path = await self.fetch(menu, download, lambda: output_path(menu), progress)
                saved_video(uid, menu, path)
            menu.saved = path
            size = path.stat().st_size
            rows = menu.episode_buttons()
            if len(menu.hits) > 1:
                rows.append([Button.inline("‹ К результатам", f"film@{menu.index // PAGE}")])
            note = "Уже в папке downloads." if reused else "Сохранено на компьютере в папке downloads."
            status = (f"✅ {menu.movie.name}\n{menu.video.resolution} · {size/MIB:.1f} МиБ\n"
                      f"{note}")
            if size > UPLOAD_LIMIT:
                rows.insert(0, [Button.inline("Отправить видео частями", "parts")])
            else:
                await menu.show(status + "\n\nОтправляю в чат…")
                try:
                    await self.client.send_video(uid, FSInputFile(path), caption=menu.delivery_caption,
                                                 supports_streaming=True, request_timeout=240)
                except TelegramAPIError:
                    rows.insert(0, [Button.inline("Повторить отправку", "send")])
                    status += "\n\nНе удалось передать видео в Telegram."
            await menu.show(status, rows)


async def split_video(path, folder):
    """Сегменты MP4 по ключевым кадрам. Учитываем переменный битрейт."""
    attr, = await asyncio.to_thread(video_attributes, path)
    step = max(1, int(attr.duration * UPLOAD_LIMIT * 0.78 / path.stat().st_size))
    for attempt in range(5):
        base = Path(folder) / str(attempt)
        base.mkdir()
        process = await asyncio.create_subprocess_exec(
            imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
            "-protocol_whitelist", "file", "-i", str(path), "-map", "0", "-c", "copy",
            "-f", "segment", "-segment_time", str(step), "-reset_timestamps", "1",
            "-segment_format_options", "movflags=+faststart", str(base / "%04d.mp4"),
            stderr=asyncio.subprocess.DEVNULL)
        try:
            code = await process.wait()
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        parts = sorted(base.glob("*.mp4"))
        if code or not parts:
            break
        largest = max(p.stat().st_size for p in parts)
        if largest <= UPLOAD_LIMIT:
            return parts
        for part in parts:
            part.unlink()
        step = max(1, int(step * UPLOAD_LIMIT * 0.82 / largest))
    raise MovieError("Не получилось разделить видео. Целый MP4 сохранён на компьютере.")


async def send_parts(bot, uid, menu):
    path = menu.saved
    if not path.is_file() or path.is_symlink() or path.parent != DOWNLOADS:
        raise MovieError("Файл недоступен. Загрузите видео ещё раз.")
    await menu.show("Готовлю части для Telegram…\n/cancel — остановить")
    with TemporaryDirectory(dir=DATA) as folder:
        parts = await split_video(path, folder)
        for start in range(0, len(parts), 5):
            batch = parts[start:start + 5]
            await menu.show(f"Отправляю видео · {start + 1}–{start + len(batch)} из {len(parts)}\n/cancel — остановить")
            media = [InputMediaVideo(media=FSInputFile(p), supports_streaming=True,
                                     caption=f"{menu.movie.name} · {i}/{len(parts)}")
                     for i, p in enumerate(batch, start + 1)]
            while True:
                try:
                    if len(media) == 1:
                        await bot.send_video(uid, media[0].media, caption=media[0].caption,
                                             supports_streaming=True, request_timeout=300)
                    else:
                        await bot.send_media_group(uid, media, request_timeout=600)
                    break
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after + 1)
    await menu.show(f"Отправлено частей — {len(parts)}. Целый файл остался в downloads.", menu.episode_buttons())


class TelegramSession(AiohttpSession):
    async def make_request(self, bot, method, timeout=None):
        try:
            return await super().make_request(bot, method, timeout)
        except TelegramNetworkError:
            # После смены сети не держим старый адрес Telegram до истечения TTL.
            connector = (await self.create_session()).connector
            if connector:
                connector.clear_dns_cache()
            if method.__api_method__ != "editMessageText":
                raise
            await asyncio.sleep(0.6)
            return await super().make_request(bot, method, timeout)


async def run_local(token, interface, allowed):
    async with Bot(token, session=TelegramSession()) as bot, session(interface) as http:
        me = await bot.get_me()
        if (await bot.get_webhook_info()).url:
            raise MovieError("У бота есть действующий вебхук. Локальный опрос не запущен.")
        access = Access(me.id, allowed)
        app = LocalMovieBot(bot, http, access.allowed)
        with suppress(TelegramAPIError):
            if not await bot.get_my_commands():
                await bot.set_my_commands([BotCommand(command=k, description=v) for k, v in COMMANDS])
        dp = Dispatcher()

        @dp.message(F.chat.type == "private", F.text)
        async def on_message(message):
            uid, text = message.from_user.id, message.text
            if access.claim(uid, text):
                text = "/start"
            if uid not in access.allowed:
                await message.answer(f"Ваш ID — {uid}. Для доступа откройте личную ссылку запуска.")
                return

            async def respond(value):
                return Reply(await message.answer(value))

            await app.message(SimpleNamespace(is_private=True, sender_id=uid, raw_text=text, respond=respond,
                                              fast_reply=lambda: Reply(message, new=True)))

        @dp.callback_query(F.message.chat.type == "private", F.data)
        async def on_callback(query):
            await app.click(SimpleNamespace(is_private=True, sender_id=query.from_user.id,
                                            message_id=query.message.message_id, data=query.data.encode(),
                                            answer=query.answer))

        @dp.errors()
        async def on_error(event):
            logging.warning("Ошибка Telegram (%s)", type(event.exception).__name__)
            return True

        print(f"@{me.username} · Bot API · каталог через {interface or 'системный маршрут'}", flush=True)
        await dp.start_polling(bot, polling_timeout=20, close_bot_session=False,
                               allowed_updates=["message", "callback_query"])

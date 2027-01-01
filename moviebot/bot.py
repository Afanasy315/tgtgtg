"""Общее меню кинобота и отправка через MTProto."""

import asyncio
import logging
import os
import re
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import aiohttp
import imageio_ffmpeg
from dotenv import load_dotenv
from telethon import Button, TelegramClient, errors, events, functions, types

from .catalog import Movie, Season, search, seasons, select_episode, variants
from .media import MAX_FILE, MovieError, Video, best_quality, check_url, download, session

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "moviebot"
HELP = ("🎬 Поиск фильмов и сериалов\n\n"
        "Пришлите название, например «Материнский инстинкт 2024» или «Кухня S01E02».\n\n"
        "⬇ Выберите номер в списке для загрузки в лучшем доступном качестве.\n"
        "📺 Откройте сериал, чтобы выбрать сезон и серию.\n"
        "⚙️ Настройте качество, озвучку и субтитры.\n\n"
        "/recent — последние запросы\n"
        "/cancel — остановить загрузку\n"
        "/id — узнать свой ID")
PAGE = 6
COMMANDS = [("start", "Как найти фильм или сериал"), ("recent", "Последние запросы"),
            ("get", "Поиск по названию"), ("cancel", "Остановить загрузку"), ("id", "Мой ID")]


@dataclass
class Menu:
    message: object
    hits: list[Movie]
    index: int = 0
    videos: list[Video] = field(default_factory=list)
    quality: int = 0
    audio: int = 0
    sub: int | None = None
    burn: bool = False
    actions: set[bytes] = field(default_factory=set)
    counts: dict[int, Season] = field(default_factory=dict)
    season: int = 0
    selected: Movie | None = None
    saved: Path | None = None
    local: bool = False
    automatic: bool = False
    all_hits: tuple[Movie, ...] = ()
    category: str = "all"
    recent: tuple[str, ...] = ()

    @property
    def movie(self):
        return self.selected or self.hits[self.index]

    @property
    def video(self):
        return self.videos[self.quality]

    @property
    def can_download(self):
        return self.local or self.video.size <= MAX_FILE

    @property
    def delivery_caption(self):
        return f"🎬 {self.movie.name}" if self.automatic else self.caption

    @property
    def cache_key(self):
        v = self.video
        return (self.movie.page, v.video_id or v.url, v.sha1, self.caption, self.quality, self.audio, self.sub)

    @property
    def editions(self):
        return list(dict.fromkeys(v.edition for v in self.videos))

    @property
    def qualities(self):
        return [i for i, v in enumerate(self.videos) if v.edition == self.video.edition]

    @property
    def caption(self):
        v = self.video
        subs = v.subs[self.sub].name if self.sub is not None else "выкл."
        if self.sub is not None:
            subs += " · в кадре" if self.burn else " · отдельная дорожка"
        source = v.provider or ("Rutube" if v.edition else self.movie.source)
        audio = re.sub(r"^озвучка[: ]+\s*", "", v.audio[self.audio].name, flags=re.I)
        return (f"🎬 {self.movie.name}\n{source} · {v.quality}\n"
                f"Озвучка — {audio}\nСубтитры — {subs}")

    async def show(self, title, rows=()):
        self.actions = {b.type.data for row in rows for b in row if isinstance(b.type, types.InlineButtonTypeCallback)}
        with suppress(errors.MessageNotModifiedError):
            await self.message.edit(title, buttons=list(rows) or None, parse_mode=None, link_preview=False)

    async def listing(self, kind, page=0, *, retry=None):
        start = page * PAGE
        if kind == "film":
            if not self.all_hits:
                self.all_hits = tuple(self.hits)
            title = {"all": "Выберите фильм или сериал", "films": "Фильмы", "series": "Сериалы"}[self.category]
            labels = [m.name if len(m.name) <= 600 else m.name[:599] + "…" for m in self.hits]
            if len(labels) > PAGE:
                title += f" · {start + 1}–{min(start + PAGE, len(labels))} из {len(labels)}"
            title += "\n"
        elif kind == "season":
            title = self.movie.name.rsplit(" · ", 1)[0] + "\nВыберите сезон"
            labels = [f"Сезон {s} · серий в каталоге — {part.count}" for s, part in self.counts.items()]
        elif kind == "episode":
            title = self.movie.name.rsplit(" · ", 1)[0] + f"\nСезон {self.season} · Выберите серию"
            labels = [f"Серия {i}" for i in range(1, self.counts[self.season].count + 1)]
        elif kind == "edition":
            title = "Выберите озвучку по описанию записи"
            labels = self.editions
        elif kind == "quality":
            title = "Выберите качество"
            labels = [self.videos[i].quality for i in self.qualities]
        elif kind == "audio":
            title = "Выберите озвучку"
            labels = [t.name for t in self.video.audio]
        else:
            title = "Выберите субтитры"
            labels = ["Без субтитров"] + [t.name for t in self.video.subs]
        rows = []
        for i, label in enumerate(labels[start:start + PAGE], start):
            icon = "↻ Повторить · " if i == retry else "⬇ "
            if kind == "film":
                movie = self.hits[i]
                source = f" · {movie.source}" if labels.count(label) > 1 else ""
                title += f"\n{i + 1}. {label}{source}"
                series = movie.is_series and not movie.episode
                short = label.removesuffix(" · сериал")
                if len(short) > 22:
                    short = movie.title
                if len(short) > 22:
                    short = "Сезоны" if series else "Скачать"
                icon = "↻ " if i == retry else "📺 " if series else "⬇ "
                label = f"{i + 1} · " + ("Повторить" if i == retry else short)
                if series:
                    rows.append([Button.inline(icon + label, f"film:{i}")])
                    continue
            if kind in ("film", "episode"):
                rows.append([Button.inline(icon + label, f"get_{kind}:{i}"),
                             Button.inline("⚙️", f"{kind}:{i}")])
            else:
                rows.append([Button.inline(label[:62], f"{kind}:{i}")])
        nav = []
        if start:
            nav.append(Button.inline("‹ Назад", f"{kind}@{page-1}"))
        if start + PAGE < len(labels):
            nav.append(Button.inline("Ещё ›", f"{kind}@{page+1}"))
        if nav:
            rows.append(nav)
        if kind == "film":
            count = len(self.all_hits)
            series = sum(m.is_series for m in self.all_hits)
            if 0 < series < count:
                options = [("all", f"Все {count}"), ("films", f"Фильмы {count-series}"), ("series", f"Сериалы {series}")]
                rows.append([Button.inline(("✓ " if self.category == key else "") + name, f"filter:{key}")
                             for key, name in options])
        if kind == "episode":
            rows.append([Button.inline("‹ К сезонам", f"season@{list(self.counts).index(self.season) // PAGE}")])
        elif kind == "season":
            if len(self.hits) > 1:
                rows.append([Button.inline("‹ К результатам", f"film@{self.index // PAGE}")])
        elif kind != "film":
            rows.append([Button.inline("К карточке", "card")])
        await self.show(title, rows)

    async def filter_results(self, category):
        self.category = category
        self.hits = [m for m in self.all_hits if category == "all" or m.is_series == (category == "series")]
        self.index, self.selected, self.videos, self.saved = 0, None, [], None
        await self.listing("film")

    def episode_buttons(self):
        if not self.selected:
            return []
        episode = self.selected.episode
        row = [Button.inline("‹ К сериям", f"episode@{(episode - 1) // PAGE}")]
        if episode < self.counts[self.season].count:
            row.append(Button.inline("Следующая серия ›", f"episode:{episode}"))
        return [row]

    def direct_link(self):
        if not self.videos or self.video.hls or len(self.video.url) > 500:
            return []
        check_url(self.video.url)
        return [[Button.url("Скачать исходный файл", self.video.url)]]

    async def card(self):
        v = self.video
        rows = []
        if self.can_download:
            rows.append([Button.inline("⬇ Получить MP4", "send")])
        if len(self.qualities) > 1:
            rows.append([Button.inline("Качество", "quality@0")])
        if len(self.editions) > 1:
            rows.append([Button.inline("Озвучка · версии", "edition@0")])
        if len(v.audio) > 1:
            rows.append([Button.inline("Аудиодорожка" if v.edition else "Озвучка", "audio@0")])
        if v.subs:
            rows.append([Button.inline("Субтитры", "sub@0")])
        if self.sub is not None:
            rows.append([Button.inline("Оставить отдельной дорожкой" if self.burn else "Вшить в кадр · медленнее", "burn")])
        rows.extend(self.direct_link())
        rows.extend(self.episode_buttons())
        if len(self.hits) > 1:
            rows.append([Button.inline("‹ К результатам", f"film@{self.index // PAGE}")])
        note = "" if self.can_download else "\n\nБольше 2000 МБ. Выберите качество ниже."
        await self.show(self.caption + note, rows)

    async def open(self, http, index, *, quick=False):
        self.index = index
        self.selected, self.season, self.counts = None, 0, {}
        self.videos = []
        if self.movie.has_seasons:
            await self.show(f"Проверяю сезоны · {self.movie.title}")
            self.counts = await seasons(http, self.movie)
            if not self.movie.episode:
                return await self.listing("season")
            self.season = self.movie.season
            return await self.open_episode(http, self.movie.episode, quick=quick)
        await self.load_videos(http, quick)

    async def open_episode(self, http, episode, *, quick=False):
        previous = self.video if self.videos and not self.automatic else None
        audio, sub, burn = self.audio, self.sub, self.burn
        self.selected = select_episode(self.hits[self.index], self.counts, self.season, episode)
        await self.load_videos(http, quick and not previous)
        if previous and previous.edition in self.editions:
            # Ссылки и порядок дорожек у соседних серий могут различаться.
            self.choose_edition(previous.edition)
            self.quality = next((i for i in self.qualities if self.videos[i].height == previous.height), self.quality)
            self.audio = next((i for i, t in enumerate(self.video.audio) if t.name == previous.audio[audio].name), 0)
            if sub is not None:
                self.sub = next((i for i, t in enumerate(self.video.subs) if t.name == previous.subs[sub].name), None)
                self.burn = self.sub is not None and burn

    async def load_videos(self, http, quick):
        self.automatic = quick
        self.saved = None
        self.videos = []
        await self.show(f"Ищу видео · {self.movie.name}")
        self.videos = await asyncio.wait_for(variants(http, self.movie, quick=quick), 35 if quick else 50)
        self.choose_edition(self.videos[0].edition)

    def choose_edition(self, edition):
        self.quality = best_quality(self.videos, edition, limit=None if self.local else MAX_FILE)
        self.audio, self.sub, self.burn = 0, None, False


def video_attributes(path):
    with closing(imageio_ffmpeg.read_frames(str(path))) as frames:
        info = next(frames)
    width, height = info["size"]
    return [types.DocumentAttributeVideo(info["duration"], width, height, supports_streaming=True)]


class MovieBot:
    local = False
    help_text = HELP

    def __init__(self, client, http, allowed):
        self.client = client
        self.http = http
        self.allowed = allowed
        self.menus = {}
        self.busy = {}
        self.cache = {}
        self.searches = {}
        self.history = {}
        self.slot = asyncio.Semaphore(1)

    async def lookup(self, query):
        key = " ".join(query.casefold().replace("ё", "е").split())
        expiry, cached = self.searches.get(key, (0, ()))
        if monotonic() < expiry:
            return list(cached)
        hits = await search(self.http, query)
        if hits:
            if len(self.searches) >= 128:
                self.searches.pop(next(iter(self.searches)))
            self.searches[key] = (monotonic() + 600, tuple(hits))
        return hits

    async def results(self, uid, menu, query, hits):
        menu.hits, menu.all_hits, menu.category = hits, tuple(hits), "all"
        if not hits:
            return await menu.show("Ничего не найдено. Попробуйте оригинальное название или уберите год.")
        previous = self.history.get(uid, [])
        self.history[uid] = [query] + [q for q in previous if q.casefold() != query.casefold()][:7]
        await menu.listing("film")

    async def message(self, event):
        if not event.is_private or not event.raw_text:
            return
        uid = event.sender_id
        query = event.raw_text.strip()
        if query == "/id" or uid not in self.allowed:
            note = "" if uid in self.allowed else "\nДоступ закрыт. Передайте ID владельцу бота."
            return await event.respond(f"Ваш ID — {uid}{note}")
        if query == "/cancel":
            if uid in self.busy:
                self.busy[uid].cancel()
            self.menus.pop(uid, None)
            return await event.respond("Отменено. Пришлите название для нового поиска.")
        if query in ("/start", "/help", "/get"):
            return await event.respond(self.help_text)
        if uid in self.busy:
            return await event.respond("Задача уже выполняется. Для остановки отправьте /cancel.")
        self.busy[uid] = asyncio.current_task()
        lookup = None
        try:
            if query == "/recent":
                recent = tuple(self.history.get(uid, []))
                if not recent:
                    return await event.respond("Здесь появятся последние запросы. Пришлите название фильма.")
                msg = await event.respond("Последние запросы")
                menu = self.menus[uid] = Menu(msg, [], local=self.local, recent=recent)
                rows = [[Button.inline(q[:55], f"recent:{i}")] for i, q in enumerate(recent)]
                return await menu.show("Последние запросы", rows + [[Button.inline("Очистить", "clear_recent")]])
            query = query.removeprefix("/get ").strip()
            lookup = asyncio.create_task(self.lookup(query))
            # При быстром ответе отправляем список сразу, без промежуточного сообщения.
            fast_reply = getattr(event, "fast_reply", None)
            if fast_reply and (await asyncio.wait({lookup}, timeout=0.3))[0]:
                msg = fast_reply()
            else:
                msg = await event.respond("Ищу фильмы и сериалы…")
            menu = self.menus[uid] = Menu(msg, [], local=self.local)
            await self.results(uid, menu, query, await lookup)
        except Exception as exc:
            await self.problem(uid, exc)
        finally:
            if lookup:
                lookup.cancel()
                await asyncio.gather(lookup, return_exceptions=True)
            self.busy.pop(uid, None)

    async def click(self, event):
        uid = event.sender_id
        menu = self.menus.get(uid)
        if (not event.is_private or uid not in self.allowed or not menu
                or menu.message.id != event.message_id or event.data not in menu.actions):
            return await event.answer("Меню устарело. Повторите поиск.")
        if uid in self.busy:
            return await event.answer("Задача уже выполняется.")
        self.busy[uid] = asyncio.current_task()
        try:
            await event.answer()
            action = event.data.decode()
            if action == "clear_recent":
                self.history.pop(uid, None)
                menu.recent = ()
                return await menu.show("История поиска очищена.")
            if action.startswith("recent:"):
                query = menu.recent[int(action.split(":")[1])]
                return await self.results(uid, menu, query, await self.lookup(query))
            if action.startswith("filter:"):
                return await menu.filter_results(action.split(":")[1])
            if "@" in action:
                kind, page = action.split("@")
                return await menu.listing(kind, int(page))
            if action == "send":
                return await self.send(uid, menu)
            if action == "parts" and menu.saved:
                from .local import send_parts
                async with self.slot:
                    return await send_parts(self.client, uid, menu)
            if action == "burn":
                menu.burn = not menu.burn
            if ":" in action:
                kind, index = action.split(":")
                i = int(index)
                get = kind.startswith("get_")
                kind = kind.removeprefix("get_")
                if kind == "film":
                    await menu.open(self.http, i, quick=get)
                    if not menu.videos:
                        return
                elif kind == "season":
                    menu.season = list(menu.counts)[i]
                    menu.selected = None
                    menu.videos = []
                    return await menu.listing("episode")
                elif kind == "episode":
                    await menu.open_episode(self.http, i + 1, quick=get)
                elif kind == "edition":
                    menu.choose_edition(menu.editions[i])
                elif kind == "quality":
                    previous = menu.video
                    menu.quality = menu.qualities[i]
                    if menu.video.audio != previous.audio:
                        menu.audio = 0
                    if menu.video.subs != previous.subs:
                        menu.sub, menu.burn = None, False
                elif kind == "audio":
                    menu.audio = i
                elif kind == "sub":
                    menu.sub = i - 1 if i else None
                    if not i:
                        menu.burn = False
                if get and menu.can_download:
                    return await self.send(uid, menu)
            await menu.card()
        except Exception as exc:
            await self.problem(uid, exc)
        finally:
            self.busy.pop(uid, None)

    async def problem(self, uid, exc):
        logging.warning("Ошибка кино-бота (%s)", type(exc).__name__)
        menu = self.menus.get(uid)
        if menu and (not menu.videos or (menu.automatic and not menu.saved
                                         and isinstance(exc, (MovieError, aiohttp.ClientError, asyncio.TimeoutError)))):
            if menu.selected:
                retry = menu.selected.episode - 1
                return await menu.listing("episode", retry // PAGE, retry=retry)
            if menu.hits:
                return await menu.listing("film", menu.index // PAGE, retry=menu.index)
            return await menu.show("Попробуйте другое название или уберите год.")
        if isinstance(exc, MovieError):
            text = str(exc)
        elif isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError)):
            text = "Источник не ответил или оборвал загрузку. Попробуйте ещё раз."
        elif isinstance(exc, errors.RPCError):
            text = "Telegram не принял запрос. Повторите позже."
        else:
            text = "Не удалось обработать запись. Попробуйте другую версию фильма."
        if menu:
            buttons = [[Button.inline("К результатам", f"film@{menu.index // PAGE}")]] if menu.hits else []
            await menu.show(text, menu.direct_link() + menu.episode_buttons() + buttons)

    async def fetch(self, menu, loader, path, progress):
        """Повторяем только скачивание. Отправка в Telegram выполняется один раз."""
        async def attempt():
            limit = max(MAX_FILE, int(menu.video.size * 1.25)) if menu.local else MAX_FILE
            return await loader(self.http, menu.video, path(), audio=menu.audio, sub=menu.sub,
                                burn=menu.burn, limit=limit, progress=progress)

        if not menu.automatic:
            return await attempt()
        # При автоматическом выборе можно перейти к меньшему разрешению той же записи.
        lower = sorted((i for i in menu.qualities if 0 < menu.videos[i].height < menu.video.height
                        and (menu.local or menu.videos[i].size <= MAX_FILE)),
                       key=lambda i: menu.videos[i].height, reverse=True)
        failed = set()
        for index in [menu.quality, *lower[:1]]:
            menu.quality = index
            if failed:
                await menu.show(f"🎬 {menu.movie.name}\nПовторяю загрузку · {menu.video.quality}\n/cancel — остановить")
            try:
                return await attempt()
            except (MovieError, aiohttp.ClientError, asyncio.TimeoutError):
                failed.add(menu.video.video_id or menu.video.url)
        videos = await asyncio.wait_for(variants(self.http, menu.movie, quick=True, exclude=failed), 35)
        menu.videos = videos
        menu.choose_edition(videos[0].edition)
        await menu.show(f"🎬 {menu.movie.name}\nДругой источник · {menu.video.quality}\n/cancel — остановить")
        return await attempt()

    async def send(self, uid, menu):
        if self.slot.locked():
            await menu.show("В очереди. Для остановки отправьте /cancel.")
        async with self.slot:
            key = menu.cache_key
            if key in self.cache:
                try:
                    await self.client.send_file(uid, self.cache[key], caption=menu.delivery_caption, parse_mode=None)
                except (errors.FileReferenceExpiredError, errors.FileReferenceInvalidError, errors.FileReferenceEmptyError):
                    self.cache.pop(key)
                else:
                    await menu.show("Готово · из кэша Telegram", menu.episode_buttons())
                    return
            await menu.show(f"Скачиваю · {menu.movie.name}\n{menu.video.quality}\n/cancel — остановить")
            stage, last = "Скачиваю", monotonic()

            async def progress(done, total):
                nonlocal last
                if menu.video.parts and stage == "Скачиваю" and done == total:
                    with suppress(errors.RPCError):
                        await menu.show(f"Объединяю части · {menu.movie.name}\n/cancel — остановить")
                    return
                if total and monotonic() - last > 6:
                    last = monotonic()
                    with suppress(errors.RPCError):
                        await menu.show(f"{stage} · {done / total:.0%} · {menu.video.resolution}\n/cancel — остановить")

            with TemporaryDirectory(dir=DATA) as folder:
                name = re.sub(r"[^\w .()-]", "", menu.movie.name)[:55].strip(" .") or "Фильм"
                path = await self.fetch(menu, download, lambda: Path(folder) / (name + ".mp4"), progress)
                stage = "Отправляю в Telegram"
                await menu.show(stage + "…\n/cancel — остановить")
                attrs = await asyncio.to_thread(video_attributes, path)
                sent = await self.client.send_file(uid, str(path), caption=menu.delivery_caption, parse_mode=None,
                                                   supports_streaming=True, attributes=attrs,
                                                   progress_callback=progress)
                if len(self.cache) >= 64:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[menu.cache_key] = sent.media
            await menu.show("Готово · видео в чате", menu.episode_buttons())


async def run(interface=None):
    load_dotenv(ROOT / ".env")
    token = os.getenv("MOVIE_BOT_TOKEN", "").strip()
    api_id, api_hash = os.getenv("API_ID", "").strip(), os.getenv("API_HASH", "").strip()
    ids = [s.strip() for s in os.getenv("MOVIE_USER_IDS", "").split(",") if s.strip()]
    if not re.fullmatch(r"\d+:[\w-]+", token):
        raise MovieError("Заполните MOVIE_BOT_TOKEN в .env.moviebot.")
    if not all(s.isdecimal() and int(s) > 0 for s in ids):
        raise MovieError("Укажите числовые MOVIE_USER_IDS через запятую.")
    DATA.mkdir(parents=True, exist_ok=True)
    if not api_id and not api_hash:
        from .local import run_local
        return await run_local(token, interface, set(map(int, ids)))
    if not api_id.isdecimal() or not re.fullmatch(r"[\da-fA-F]{32}", api_hash):
        raise MovieError("Для MTProto укажите оба параметра API_ID и API_HASH.")
    bot_id = int(token.split(":")[0])
    client = TelegramClient(str(DATA / f"bot-{bot_id}"), int(api_id), api_hash)
    try:
        await client.start(bot_token=token)
        me = await client.get_me()
        if not me.bot or me.id != bot_id:
            raise MovieError("Сессия не принадлежит указанному боту.")
        async with session(interface) as http:
            app = MovieBot(client, http, set(map(int, ids)))
            client.add_event_handler(app.message, events.NewMessage(incoming=True))
            client.add_event_handler(app.click, events.CallbackQuery())
            await client(functions.bots.SetBotCommandsRequest(types.BotCommandScopeDefault(), "", [
                types.BotCommand(name, description) for name, description in COMMANDS]))
            print(f"@{me.username} запущен. Разрешено пользователей — {len(ids)}.", flush=True)
            await client.run_until_disconnected()
    finally:
        await client.disconnect()

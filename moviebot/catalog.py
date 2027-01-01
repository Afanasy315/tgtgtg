"""Поиск по названиям. Временные ссылки Rutube получаем при открытии карточки."""

import asyncio
import html
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from difflib import SequenceMatcher
from pathlib import PurePosixPath
from time import monotonic
from urllib.parse import quote, urlencode, urljoin
from weakref import WeakKeyDictionary

import aiohttp

from .media import MovieError, Track, Video, check_url, hls_videos, playlist, read
from .tvigle import episode_videos, series_hits, series_seasons

ARCHIVE = "https://archive.org"
MOSFILM = "https://www.mosfilm.ru"
BLENDER = "https://download.blender.org"
TVIGLE = "https://www.tvigle.ru"
MAIL = "https://kino.mail.ru"
ANGEL = "https://storage.googleapis.com/shaka-demo-assets/angel-one-hls/hls.m3u8"
BIP = "https://devstreaming-cdn.apple.com/videos/streaming/examples/img_bipbop_adv_example_ts/master.m3u8"


@dataclass(frozen=True)
class Movie:
    title: str
    source: str
    key: str
    year: str = ""
    is_series: bool = False
    duration: int = 0
    season: int = 0
    episode: int = 0
    season_year: str = ""
    original: str = ""
    alternatives: tuple["Movie", ...] = ()
    rating: float = 0

    @property
    def name(self):
        title = f"{self.title} ({self.year})" if self.year and self.year not in self.title else self.title
        if self.episode:
            return f"{title} · S{self.season:02}E{self.episode:02}"
        return title + (" · сериал" if self.is_series else "")

    @property
    def page(self):
        if self.source == "Мосфильм":
            return MOSFILM + self.key
        if self.source == "Archive":
            return f"{ARCHIVE}/details/{self.key}"
        return self.key

    @property
    def has_seasons(self):
        return self.is_series and self.source in ("Кино Mail", "Tvigle")


CHAIRS = Movie("12 стульев", "Мосфильм", "/cinema/films/dvenadtsat-stulev/", "1971")
# Две публикации киноконцерна «Мосфильм» на Rutube, в порядке показа.
CHAIRS_PARTS = ("4232221505bec06a96915d745c00885a", "c6cf0c4f2993c9a73f1de1eb8afae952")
MIRONOV_ID = "14124f970633d886f49730aa53a237aa"
MIRONOV = Movie("12 стульев — Андрей Миронов", "Rutube", f"https://rutube.ru/video/{MIRONOV_ID}/", "1976")


FEATURED = [
    (MIRONOV, "Двенадцать стульев"),
    (CHAIRS, "Двенадцать стульев"),
    (Movie("Сцена в саду Раундхэй", "Archive", "Roundhay_Garden_Scene", "1888"), "Roundhay Garden Scene"),
    (Movie("Путешествие на Луну", "Archive", "ATripToTheMoon20Fps", "1902"), "A Trip to the Moon"),
    (Movie("Носферату, симфония ужаса", "Archive", "Nosferatu1922", "1922"), "Nosferatu"),
    (Movie("Человек с киноаппаратом", "Archive", "ChelovekskinoapparatomManWithAMovieCamera", "1929"),
     "Man with a Movie Camera"),
    (Movie("Большой Бак", "Archive", "BigBuckBunny_328", "2008"), "Big Buck Bunny"),
    (Movie("Синтел", "Archive", "Sintel", "2010"), "Sintel"),
    (Movie("Слёзы стали", "Blender", BLENDER + "/demo/movies/ToS/", "2012"), "Tears of Steel"),
    (Movie("Angel One", "Тест HLS", ANGEL), "тест озвучки"),
    (Movie("Bip Bop", "Тест HLS", BIP), "тест потока"),
]


def clean(text):
    return " ".join(re.findall(r"[^\W_]+", text.lower().replace("ё", "е")))[:110]


async def text(http, url):
    data, _ = await read(http, url)
    return data.decode("utf-8-sig")


async def archive_search(http, title, year):
    query = (f'mediatype:movies AND title:"{title}" AND (format:"MPEG4" OR format:"h.264" '
             'OR format:"512Kb MPEG4") AND NOT access-restricted-item:true')
    if year:
        query += " AND year:" + year
    params = urlencode({"q": query, "fl[]": ["identifier", "title", "year"],
                        "sort[]": "downloads desc", "rows": 12, "output": "json"}, doseq=True)
    docs = json.loads(await text(http, ARCHIVE + "/advancedsearch.php?" + params))["response"]["docs"]
    return [Movie(" ".join(str(d["title"]).split()), "Archive", d["identifier"], str(d.get("year") or "")[:4])
            for d in docs if d.get("title") and re.fullmatch(r"[\w.-]+", d.get("identifier", ""))
            and d["identifier"] not in (".", "..")]


async def mosfilm_search(http, title, year):
    page = await text(http, MOSFILM + "/cinema/films/?" + urlencode({"search": title}))
    cards = re.findall(r'<a href="(/cinema/films/[\w-]+/)"[^>]*class="card-shiny[^>]*>(.*?)</a>', page, re.S)
    results = []
    for path, body in cards:
        name = re.search(r'class="card-shiny__title[^"]*">([^<]+)', body)
        date = re.search(r"<span>(\d{4})</span>", body)
        if name and date and (not year or date[1] == year):
            results.append(Movie(html.unescape(name[1]).strip(), "Мосфильм", path, date[1]))
    return results[:10]


_tvigle_pages = WeakKeyDictionary()


async def tvigle_data(http, url, section):
    # Список серий и данные сезона часто приходят вместе. Доступ к видео проверяем заново.
    cache = _tvigle_pages.setdefault(http, {})
    expires, info = cache.get(url, (0, {}))
    if expires > monotonic() and section in info:
        return info[section]
    for attempt in range(2):
        page = await text(http, url)
        tag = re.search(r'<script id="__NEXT_DATA__"[^>]*>', page)
        if tag:
            state, _ = json.JSONDecoder().raw_decode(page[tag.end():].lstrip())
            parts = state.get("props", {}).get("pageProps", {}).get("fallback") or {}
            if parts:
                break
        if not attempt:
            await asyncio.sleep(0.25)
    else:
        raise MovieError("Не удалось прочитать каталог Tvigle.")
    by_section = {}
    for key, value in parts.items():
        match = re.match(r'@"(\w+)",', key)
        if match and isinstance(value, dict):
            by_section.setdefault(match[1], value)
    info = {s: by_section[s] for s in ("productInfo", "productVideos", "productGroupVideos") if s in by_section}
    if info:
        if len(cache) >= 24:
            cache.pop(next(iter(cache)))
        cache[url] = (monotonic() + 180, info)
    return by_section.get(section, {})


async def tvigle_search(http, title, year):
    data = await tvigle_data(http, TVIGLE + "/search/?" + urlencode({"q": title}), "search")
    films = [Movie(r["name"], "Tvigle", f'{TVIGLE}/video/{r["slug"]}/', str(r.get("release_year_start") or ""))
            for r in data.get("results", []) if r.get("kind") == "film" and r.get("is_paid") is False
            and re.fullmatch(r"[a-z0-9_-]+", r.get("slug", "")) and title in clean(r["name"])
            and (not year or year == str(r.get("release_year_start")))][:6]
    return films + series_hits(data, title, year)


async def tvigle_videos(http, movie):
    data = await tvigle_data(http, movie.page, "productVideoInfo")
    if (not data.get("can_play") or data.get("is_paid") is not False or data.get("is_soon")
            or data.get("content_provider") != "cloud" or not str(data.get("content_id")).isdecimal()):
        raise MovieError("У Tvigle нет открытой записи.")
    return await tvigle_files(http, data["content_id"])


async def tvigle_files(http, content_id):
    if not str(content_id).isdecimal():
        raise MovieError("Нет номера видео Tvigle.")
    url = f'https://cloud.tvigle.ru/api/play/video/{content_id}/'
    player = json.loads(await text(http, url))
    items = (player.get("playlist") or {}).get("items")
    if not items:
        raise MovieError("У Tvigle нет открытой записи.")
    item = items[0]
    if item.get("isGeoBlocked") or item.get("errorMessage") or item.get("isPaid"):
        raise MovieError("Tvigle ограничивает доступ к этой записи.")
    sizes = (item.get("video_files_size") or {}).get("mp4", {})
    files = (item.get("videos") or {}).get("mp4", {})
    videos = []
    for key, src in files.items():
        if not src or not re.fullmatch(r"\d+p", key) or not str(sizes.get(key)).isdecimal():
            continue
        link = urljoin(url, src)
        check_url(link)
        videos.append(Video(link, int(key[:-1]), int(sizes[key]), (Track("Основной звук"),)))
    return sorted(videos, key=lambda v: v.height, reverse=True)


async def mail_data(http, url):
    page = await text(http, url)
    tag = re.search(r"window\.__PRELOADED_STATE__\w+\s*=\s*", page)
    if not tag:
        raise MovieError("Не удалось прочитать каталог Кино Mail.")
    state, _ = json.JSONDecoder().raw_decode(page[tag.end():])
    return state["page_data"]


async def mail_search(http, title, year, *, series_only=False):
    # Общая страница показывает только семь первых позиций каждого раздела.
    sections = [20] if series_only else [1, 20]
    pages = await asyncio.gather(*(
        asyncio.wait_for(mail_data(http, MAIL + "/search/?" + urlencode({"ent": kind, "q": title})), 6)
        for kind in sections), return_exceptions=True)
    if all(isinstance(p, Exception) for p in pages):
        raise pages[0]
    hits = []
    for section in (s for kind, data in zip(sections, pages) if isinstance(data, dict)
                    for s in data.get("sections", []) if s.get("id") == kind):
        series = section["id"] == 20
        for item in section.get("items", []):
            date = str((item.get("year") or {}).get("name") or "")
            url = urljoin(MAIL, item.get("href") or "")
            prefix = "/series_" if series else "/cinema/movies/"
            if not item.get("name") or not url.startswith(MAIL + prefix) or (year and year != date):
                continue
            duration = item.get("duration") or ""
            hours = re.search(r"(\d+)\s*ч", duration)
            mins = re.search(r"(\d+)\s*мин", duration)
            seconds = (int(hours[1]) * 3600 if hours else 0) + (int(mins[1]) * 60 if mins else 0)
            score = str(item.get("rate_score") or "0")
            hits.append(Movie(item["name"], "Кино Mail", url, date, series, seconds,
                              original=item.get("name_eng") or "",
                              rating=float(score) if re.fullmatch(r"\d{1,2}(?:\.\d+)?", score) else 0))
    return hits


@dataclass(frozen=True)
class Season:
    count: int
    year: str = ""


async def seasons(http, movie):
    if not movie.is_series:
        raise MovieError("У фильма нет сезонов.")
    if movie.alternatives:
        groups = await asyncio.gather(*(seasons(http, m) for m in (replace(movie, alternatives=()), *movie.alternatives)
                                        if m.has_seasons), return_exceptions=True)
        result = {}
        for group in groups:
            if isinstance(group, dict):
                for n, season in group.items():
                    prev = result.get(n, Season(0))
                    result[n] = Season(max(prev.count, season.count), prev.year or season.year)
        if result:
            return dict(sorted(result.items()))
        raise MovieError("Нет доступных сезонов.")
    if movie.source == "Tvigle":
        return await series_seasons(http, movie)
    data = await mail_data(http, movie.page)
    result = {}
    for part in data.get("seasons") or []:
        number, count = part.get("season_num"), (part.get("episode_total") or {}).get("count")
        if isinstance(number, int) and number > 0 and isinstance(count, int) and 0 < count <= 10_000:
            result[number] = Season(count, str(part.get("year") or ""))
    if not result:
        raise MovieError("Нет сезонов с известными сериями.")
    return dict(sorted(result.items()))


def select_episode(movie, counts, season, episode):
    if season not in counts or not 1 <= episode <= counts[season].count:
        raise MovieError("Такой серии нет в каталоге. Проверьте сезон и номер серии.")
    return replace(movie, season=season, episode=episode, season_year=counts[season].year or movie.year)


EPISODE = re.compile(
    r"\b(?:s(\d{1,3})[\s._-]*e(\d{1,4})|(\d{1,3})[xх](\d{1,4})|"
    r"(\d{1,3})(?:-й)?\s*сезон[\s.,|:–—-]+(\d{1,4})(?:-я)?\s*серия|"
    r"(?:сезон|season)\s*(\d{1,3})[\s.,|:–—-]+(?:серия|episode)\s*(\d{1,4}))\b", re.I)
SINGLE_EPISODE = re.compile(r"\b(?:(\d{1,4})(?:-я)?\s*сери[яю]|серия\s*(\d{1,4}))\b", re.I)
EPISODE_SUFFIX = re.compile(SINGLE_EPISODE.pattern + "$", re.I)


def episode_numbers(match):
    return tuple(int(n) for n in match.groups() if n is not None)


def ranked_results(found, featured, title):
    def rank(m):
        if m in featured:
            return 0
        names = (clean(m.title), clean(m.original))
        exact = title in names
        prefix = any(n.startswith(title + " ") for n in names)
        if m.source == "Мосфильм":
            if exact:
                return 1
            if names[0].startswith(title + " или "):
                return 2
        if exact:
            return 3 if m.source != "Archive" else 4
        return 5 if prefix else 6

    # Одна кнопка на выпуск. Другой год или сериал оставляем отдельным выбором.
    seen, unique = set(), {}
    def order(m):
        relevance = rank(m)
        if relevance == 3:
            return relevance, not bool(m.rating), m.is_series, -m.rating
        if relevance == 5:
            return relevance, m.source == "Archive", m.is_series, m.year or "9999"
        return relevance,

    ranked = sorted(found, key=order)
    has_match = bool(ranked) and rank(ranked[0]) < 6
    for movie in ranked:
        if (has_match and movie.source in ("Archive", "Мосфильм") and movie not in featured
                and (title not in clean(movie.title) or movie.source == "Archive" and rank(movie) == 6)):
            continue
        if movie.year == CHAIRS.year and not movie.is_series and clean(movie.title) in ("12 стульев", "двенадцать стульев"):
            movie = CHAIRS
        if movie.page in seen:
            continue
        seen.add(movie.page)
        key = (clean(movie.title), movie.year, movie.is_series, movie.season, movie.episode)
        if not (movie.year or movie.episode):
            key = movie.page
        if movie.has_seasons and key in unique and unique[key].source == movie.source:
            key = movie.page
        if key in unique:
            first = unique[key]
            unique[key] = replace(first, alternatives=first.alternatives + (movie,))
        else:
            unique[key] = movie
    return list(unique.values())


async def search(http, query: str, *, correct=True):
    query = query.strip()
    query = re.sub(r"(?i)^(?:скачай|найди)\s+|\s+скачай[!.]?$", "", query).strip()
    series_only = bool(re.search(r"(?i)^сериал\s|\sсериал$", query))
    films_only = bool(re.search(r"(?i)^фильм\s|\sфильм$", query))
    query = re.sub(r"(?i)^фильм\s+|\s+фильм$", "", query).strip()
    query = re.sub(r"(?i)^сериал\s+|\s+сериал$", "", query).strip()
    # «Гарри Поттер сериал 1 серия» означает первую серию первого сезона.
    single = EPISODE_SUFFIX.search(query)
    if single and not EPISODE.search(query):
        query = query[:single.start()] + f"S01E{episode_numbers(single)[0]}"
    episode = EPISODE.search(query)
    if episode and not query[episode.end():].strip():
        query = re.sub(r"(?i)\s+сериал$", "", query[:episode.start()].strip())
    else:
        episode = None
    title = clean(query)
    if not title:
        raise MovieError("Введите название фильма.")
    dated = re.fullmatch(r"(.+) ((?:18|19|20)\d{2})", title)
    title, year = dated.groups() if dated and int(dated[2]) <= date.today().year + 2 else (title, "")
    if re.fullmatch(r"(?:12|двенадцать) стульев (?:с )?миронов(?:ым)?", title):
        title, year = "12 стульев", year or "1976"
    found = [m for m, alt in FEATURED if (not year or year == m.year)
             and any(title == clean(n) or (len(title) >= 3 and clean(n).startswith(title + " "))
                     for n in (m.title, alt))]
    if not (episode or series_only) and found and (found[0].source == "Тест HLS" or year and len(found) == 1):
        return found
    featured = set(found)
    sources = [archive_search, mail_search]
    if episode or series_only:
        sources = [mail_search, tvigle_search]
        found = []
    elif re.search("[а-я]", title):
        sources = [mosfilm_search, tvigle_search, mail_search, archive_search]

    async def lookup(source):
        if source == mail_search and (episode or series_only):
            return await mail_search(http, title, year, series_only=True)
        return await source(http, title, year)

    groups = await asyncio.gather(*(asyncio.wait_for(lookup(s), 9) for s in sources),
                                  return_exceptions=True)
    errors = []
    for group in groups:
        if isinstance(group, Exception):
            errors.append(group)
        else:
            found.extend(group)
    if series_only:
        found = [m for m in found if m.is_series]
    elif films_only and not episode:
        found = [m for m in found if not m.is_series]
    if episode:
        season_num, episode_num = episode_numbers(episode)
        if not season_num or not episode_num:
            raise MovieError("Номера сезонов и серий начинаются с единицы.")
        found = [replace(m, season=season_num, episode=episode_num) for m in found if m.is_series]
    if not found:
        try:
            numbers = episode_numbers(episode) if episode else (0, 0)
            suffix = f"{numbers[0]} сезон {numbers[1]} серия" if episode else year
            items = await asyncio.wait_for(rutube_search(http, f"{title} {suffix}".strip()), 6)
            if episode or not series_only:
                found = recording_search(items, title, year, *numbers)
            if not found and correct and (suggestion := suggested_title(title, items)):
                query = f"{suggestion} {year}"
                if episode:
                    query += f" S{numbers[0]}E{numbers[1]}"
                elif series_only or films_only:
                    query += " сериал" if series_only else " фильм"
                return await search(http, query, correct=False)
        except SOURCE_ERRORS:
            pass
    if not found and errors:
        raise MovieError("Не все каталоги ответили. Попробуйте ещё раз или укажите оригинальное название.") from errors[0]
    return ranked_results(found, featured, title)


def archive_videos(key, data, extra_subs=()):
    if data.get("is_dark") or str(data.get("metadata", {}).get("access-restricted-item")).lower() == "true":
        raise MovieError("Для этой записи требуется доступ.")
    videos, subs = [], list(extra_subs)
    for f in data.get("files", []):
        name = f.get("name", "")
        path = PurePosixPath(name)
        if f.get("private") or not name or path.is_absolute() or ".." in path.parts or "\\" in name:
            continue
        url = f"{ARCHIVE}/download/{key}/{quote(name)}"
        if path.suffix.lower() in (".srt", ".vtt"):
            subs.append(Track(path.stem[-50:], url))
        elif path.suffix.lower() == ".mp4" and str(f.get("size", "")).isdigit():
            height = int(f["height"]) if str(f.get("height")).isdigit() else 0
            label = "5.1" if "surround" in name.lower() else "стерео" if "stereo" in name.lower() else ""
            videos.append((height, int(f["size"]), url, label, f.get("sha1") or ""))
    return [Video(url, h, size, subs=tuple(subs), label=label, sha1=sha1)
            for h, size, url, label, sha1 in sorted(videos, reverse=True) if size > 0]


async def blender_subs(http, prefix, directory):
    try:
        page = await text(http, directory)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return ()
    tracks = [Track(label, directory + path) for path, label in
              re.findall(r'href="(' + prefix + r'([\w-]+)\.srt)"', page)]
    return tuple(sorted(tracks, key=lambda t: (t.name.lower() not in ("ru", "rus"), t.name.lower())))


SOURCE_ERRORS = (MovieError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError, IndexError)
PART = re.compile(r"\b(?:(?:серия|фильм|часть)\s*(\d{1,2})|(\d{1,2})\s*(?:серия|часть))\b", re.I)
MOSFILM_CHANNEL = 25963146


async def rutube_search(http, query):
    params = urlencode({"query": query, "format": "json"})
    data = json.loads(await text(http, "https://rutube.ru/api/search/video/?" + params))
    return [i for i in data.get("results") or [] if public_video(i)]


async def multipart_videos(http, ids):
    groups = await asyncio.gather(*(rutube_videos(http, vid) for vid in ids))
    by_height = [{v.height: v for v in group} for group in groups]
    common = set.intersection(*(set(group) for group in by_height))
    results = []
    for h in sorted(common, reverse=True):
        parts = tuple(group[h] for group in by_height)
        results.append(replace(parts[0], size=sum(v.size for v in parts), subs=(), parts=parts,
                               label="обе части" if len(parts) == 2 else f"частей — {len(parts)}",
                               video_id="+".join(ids)))
    return results


async def mosfilm_videos(http, movie):
    if movie.key == CHAIRS.key:
        return await multipart_videos(http, CHAIRS_PARTS)
    page = await text(http, movie.page)
    ids = list(dict.fromkeys(re.findall(r'https://rutube\.ru/play/embed/([a-f0-9]{32})/', page)))
    count = max(map(int, re.findall(r'data-value="episode(\d+)"', page)), default=1)
    if ids and (count == 1 or (len(ids) == 1 and PART.search(clean(movie.title)))):
        return await rutube_videos(http, ids[0])
    # В старых вкладках бывают скрытые ролики или уже заменившая их полная версия.
    # Ищем текущие публикации киностудии, сверяя номер каждой части.
    try:
        items = await rutube_search(http, f"{movie.title} {movie.year}")
    except SOURCE_ERRORS:
        items = []
    numbered = {}
    wanted = clean(movie.title)
    for item in items:
        if (item.get("author") or {}).get("id") != MOSFILM_CHANNEL or movie.year not in clean(item["title"]).split():
            continue
        name = clean(item["title"].split("(")[0])
        if name == wanted:
            return await rutube_videos(http, item["id"])
        part = PART.fullmatch(name.removeprefix(wanted + " "))
        if part and name.startswith(wanted + " "):
            numbered[episode_numbers(part)[0]] = item["id"]
    if count > 1 and set(numbered) == set(range(1, count + 1)):
        return await multipart_videos(http, [numbered[i] for i in range(1, count + 1)])
    if len(ids) == count and count > 1:
        return await multipart_videos(http, ids)
    raise MovieError("Нет полной записи на странице фильма.")


async def rutube_videos(http, video_id, edition=""):
    options = json.loads(await text(http, f"https://rutube.ru/api/play/options/{video_id}/?format=json&no_404=true"))
    url = (options.get("video_balancer") or {}).get("m3u8")
    if (not url or options.get("drm_token") or options.get("is_hidden") or options.get("is_paid")
            or options.get("is_locked") or (options.get("acl_access") or {}).get("allowed") is False):
        raise MovieError("Нет доступной открытой записи Rutube.")
    seconds = options["duration"] / 1000
    subs = [Track(t.get("langTitle") or t.get("code") or "Субтитры", t["file"])
            for t in options.get("captions") or [] if t.get("file") and t.get("format") in ("srt", "vtt")]
    videos = hls_videos(await playlist(http, url), seconds, subs, edition or "Оригинал")
    return [replace(v, edition=edition, video_id=video_id) for v in videos]


def public_video(item):
    return (isinstance(item, dict) and re.fullmatch(r"[a-f0-9]{32}", item.get("id") or "") and
            not any(item.get(k) for k in ("is_hidden", "is_paid", "is_deleted", "is_locked", "is_livestream", "is_audio")))


def suggested_title(title, items):
    """Исправляем опечатку только при нескольких совпадающих подсказках."""
    if len(title) < 5:
        return
    words = len(title.split())
    candidates = Counter(" ".join(clean(item.get("title") or "").split()[:words]) for item in items)
    for candidate, count in candidates.most_common(5):
        if (count >= 2 and candidate != title and re.findall(r"\d+", candidate) == re.findall(r"\d+", title)
                and SequenceMatcher(None, title, candidate).ratio() >= 0.87):
            return candidate


def recording_search(items, title, year, season, episode):
    """Если каталоги пусты, оставляем в выдаче точные совпадения из публичного поиска."""
    hits = []
    for item in items:
        years = re.findall(r"\b(?:18|19|20)\d{2}\b", item.get("title") or "")
        release = year or (years[0] if len(years) == 1 else "")
        url = f'https://rutube.ru/video/{item["id"]}/'
        movie = Movie(title.capitalize(), "Rutube", url, release, bool(episode), season=season, episode=episode)
        if match_recording(movie, item):
            hits.append(movie)
    return hits[:8]


def match_recording(movie, item):
    """Возвращает пометку из заголовка. Не выдаём язык за проверенный."""
    if not public_video(item):
        return
    title = item.get("title") or ""
    name = clean(title)
    names = {clean(movie.title), clean(movie.original)} - {""}
    duration = item.get("duration") or 0
    if not isinstance(duration, (int, float)) or not names:
        return
    if re.search(r"\b(?:трейлер|обзор|разбор|пересказ|отрывок|тизер|реакция|все серии|фрагмент|"
                 r"аудиокнига|саундтрек|прохождение|сборник|нарезка|первые \d+ минут\w*|титры|впечатления|"
                 r"trailer|review|recap|gameplay|reaction|effect|preview|behind the scenes)\b", name):
        return
    if (item.get("category") or {}).get("id") not in (4, 5, 7, 13, 42):
        return
    if (re.search("[а-я]", clean(movie.title)) and clean(movie.title) not in name
            and not re.search(r"\b(?:дубляж|озвучка|русск\w*|rus)\b", name)):
        return
    if movie.is_series:
        matches = list(EPISODE.finditer(title))
        if duration < 180 or re.search(r"(?<!\d)\d{1,3}\s*(?:[-–—+]|и)\s*\d{1,3}(?!\d)|"
                                       r"e\d+\s*[-–—+]\s*e?\d+", title, re.I):
            return
        if matches:
            if len(matches) != 1 or episode_numbers(matches[0]) != (movie.season, movie.episode):
                return
        elif movie.season == 1 and not re.search(r"\b(?:сезон|season|s\d+)\b", name):
            matches = list(SINGLE_EPISODE.finditer(title))
            if len(matches) != 1 or episode_numbers(matches[0]) != (movie.episode,):
                return
            if not item.get("is_official") and movie.year and movie.year not in name.split():
                return
        else:
            return
        prefix = clean(title[:matches[0].start()]).removeprefix("сериал ")
        allowed = names | {f"{n} {y}" for n in names for y in (movie.year, movie.season_year) if y}
        # Детские каналы часто подписывают выпуск «Сериал, название эпизода, 1 серия».
        author = (item.get("author") or {}).get("name", "")
        if prefix not in allowed and not (item.get("is_official") and clean(author) in names
                                          and any(prefix.startswith(n + " ") for n in names)
                                          and not re.search(r"\b\d{4}\b", prefix)):
            return
    else:
        if not movie.year or movie.year not in name.split() or duration < 1200 or EPISODE.search(title):
            return
        # Одноимённые франшизы часто отличаются лишь номером части.
        parts = {clean(p.split("(")[0]).removeprefix("фильм ") for p in re.split(r"[|｜/]", title)}
        if PART.search(name) and not any(PART.search(n) for n in names):
            return
        if not parts & names and not any(re.match(re.escape(n) + r" (?:фильм |кино |дубляж )?"
                                                  + re.escape(movie.year) + r"\b", name) for n in names):
            return
    dub = re.search(r"\b(?:озвучка|дубляж|русский дубляж|на русском языке)\b:?(?:\s+[\w.-]+){0,3}", title, re.I)
    return dub[0].strip() if dub else "Язык не указан"


async def find_recordings(http, movie, quick=False, exclude=()):
    if movie.is_series and not (movie.season and movie.episode):
        raise MovieError("Сначала выберите сезон и серию.")
    if movie.is_series and not movie.season_year:
        movie = select_episode(movie, await seasons(http, movie), movie.season, movie.episode)
    if movie.is_series:
        code = f"S{movie.season:02}E{movie.episode:02}"
        queries = [f"{movie.title} {movie.season} сезон {movie.episode} серия", f"{movie.title} {code}"]
        if movie.season == 1:
            queries.append(f"{movie.title} {movie.episode} серия")
    else:
        code = movie.year
        queries = [f"{movie.title} {movie.year}", movie.title]
    if movie.original and clean(movie.original) != clean(movie.title):
        queries.append(f"{movie.original} {code}")
    tried = set(exclude)

    async def resolve(group):
        best = []
        for item, label in group[:3]:
            if item["id"] in tried:
                continue
            tried.add(item["id"])
            try:
                videos = await asyncio.wait_for(rutube_videos(http, item["id"], label), 4 if best else 12)
            except SOURCE_ERRORS:
                continue
            if videos and (not best or videos[0].height > best[0].height):
                best = videos
                if best[0].width >= 1920 or best[0].height >= 1080:
                    break
        return best

    for query in dict.fromkeys(queries):
        try:
            items = await asyncio.wait_for(rutube_search(http, query), 8)
        except SOURCE_ERRORS:
            continue
        groups = {}
        for item in sorted(items, key=lambda i: not i.get("is_official")):
            label = match_recording(movie, item)
            if label and item["id"] not in tried:
                groups.setdefault(label.casefold(), []).append((item, label))
        # Разные озвучки часто опубликованы отдельными роликами.
        unknown = groups.pop("язык не указан", [])
        choices = list(groups.values())[:3]
        if quick:
            for group in choices:
                videos = await resolve(group)
                if videos:
                    return videos
            videos = await resolve(unknown)
        else:
            results = await asyncio.gather(*(resolve(g) for g in choices))
            videos = [v for group in results for v in group] or await resolve(unknown)
        if videos:
            return videos
    raise MovieError("Видео пока недоступно.")


async def source_videos(http, movie, quick):
    if movie.source == "Rutube":
        link = re.fullmatch(r"https://rutube\.ru/video/([a-f0-9]{32})/", movie.key)
        if not link:
            raise MovieError("Не удалось определить запись Rutube.")
        results = await rutube_videos(http, link[1], "" if movie.key == MIRONOV.key else "Язык не указан")
    elif movie.source == "Archive":
        data = json.loads(await text(http, ARCHIVE + "/metadata/" + movie.key))
        subs = ()
        if not quick and movie.key == "Sintel":
            subs = await blender_subs(http, "sintel_", BLENDER + "/durian/subs/")
        results = archive_videos(movie.key, data, subs)
    elif movie.source == "Мосфильм":
        results = await mosfilm_videos(http, movie)
    elif movie.source == "Tvigle":
        results = await (episode_videos(http, movie) if movie.is_series else tvigle_videos(http, movie))
    elif movie.source == "Blender":
        page = await text(http, movie.key)
        subs = () if quick else await blender_subs(http, "TOS-", movie.key + "subtitles/")
        results = [Video(movie.key + name, int(height), int(size), (Track("English"),), subs)
                   for name, height, size in re.findall(
                       r'href="(tears_of_steel_(\d+)p\.mov)"[^\n]+?\s+(\d+)\s*$', page, re.M)]
    elif movie.source == "Тест HLS":
        results = hls_videos(await playlist(http, movie.key), 60 if movie.key == ANGEL else 600)
    else:
        raise MovieError("Неизвестный каталог.")
    if not results:
        raise MovieError("У записи нет доступного видео в поддерживаемом формате.")
    return results


async def variants(http, movie: Movie, *, quick=False, exclude=()):
    """Запасные источники только для выбранного фильма или той же серии."""
    first_error = None
    sources = (movie, *(replace(m, season=movie.season, episode=movie.episode, season_year=movie.season_year)
                        for m in movie.alternatives))
    for source in sources:
        if source.source == "Кино Mail":
            continue
        try:
            results = await source_videos(http, source, quick)
            available = [v for v in results if (v.video_id or v.url) not in exclude]
            if available:
                return [replace(v, provider=source.source) for v in available] if source != movie else available
        except SOURCE_ERRORS as exc:
            first_error = first_error or exc
    if movie.source == "Кино Mail" or (movie.year and movie.source in ("Мосфильм", "Tvigle", "Archive")):
        lookup = next((s for s in sources if s.source == "Кино Mail"), movie)
        try:
            return await find_recordings(http, lookup, quick, exclude)
        except SOURCE_ERRORS as exc:
            first_error = first_error or exc
    raise first_error or MovieError("Видео пока недоступно.")

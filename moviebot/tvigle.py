"""Бесплатные сериалы Tvigle. Доступ к видео проверяется на странице самой серии."""

import re

from .media import MovieError


def series_hits(data, title, year):
    from .catalog import Movie, TVIGLE, clean

    hits = []
    for item in data.get("results") or []:
        name, slug = item.get("name"), item.get("slug") or ""
        date = str(item.get("release_year_start") or "")
        if (item.get("kind") not in ("series", "cartoon") or item.get("is_paid") is not False
                or item.get("is_soon") or item.get("is_start") or not re.fullmatch(r"[a-z0-9_-]+", slug)
                or not name or clean(title) not in clean(name) or (year and date != year)):
            continue
        count = item.get("videos_count")
        if not isinstance(count, int) or count < (2 if item["kind"] == "cartoon" else 1):
            continue
        hits.append(Movie(name, "Tvigle", f"{TVIGLE}/video/{slug}/", date, True))
    return hits[:8]


async def _seasons(http, movie):
    from .catalog import tvigle_data

    data = await tvigle_data(http, movie.page, "productInfo")
    if data.get("is_paid") is not False or data.get("is_soon") or data.get("is_start"):
        raise MovieError("У Tvigle нет открытой записи.")
    groups = data.get("groups") or []
    seasons = {}
    for group in groups or [data]:
        count = group.get("videos_count")
        if not isinstance(count, int) or not 0 < count <= 10_000:
            continue
        if not groups:
            named = re.search(r"\bСезон\s+([1-9]\d*)$", data.get("name") or "", re.I)
            seasons[int(named[1]) if named else 1] = (count, "", None)
            break
        number = re.fullmatch(r"Сезон\s+([1-9]\d*)", group.get("season_name") or "", re.I)
        slug = group.get("slug") or ""
        if number and re.fullmatch(r"[a-z0-9_-]+", slug) and group.get("id") and not group.get("is_paid"):
            seasons[int(number[1])] = (count, slug, group["id"])
    if not seasons:
        raise MovieError("Нет доступных сезонов.")
    return dict(sorted(seasons.items()))


async def series_seasons(http, movie):
    from .catalog import Season

    groups = await _seasons(http, movie)
    return {num: Season(group[0]) for num, group in groups.items()}


async def episode_videos(http, movie):
    from .catalog import SINGLE_EPISODE, TVIGLE, episode_numbers, tvigle_data, tvigle_files

    groups = await _seasons(http, movie)
    if movie.season not in groups or not 1 <= movie.episode <= groups[movie.season][0]:
        raise MovieError("Такой серии нет в каталоге.")
    _, slug, group_id = groups[movie.season]
    url = movie.page + (slug + "/" if slug else "")
    listing = await tvigle_data(http, url, "productGroupVideos" if slug else "productVideos")
    items = listing.get("results") or []
    if movie.episode > len(items):
        raise MovieError("Серия не найдена на странице сезона.")
    item = items[movie.episode - 1]
    path = item.get("full_slug") or ""
    if (item.get("group_id") != group_id or item.get("is_paid") or not item.get("id")
            or not re.fullmatch(re.escape(url) + r"[a-z0-9_-]+/", TVIGLE + path)):
        raise MovieError("Не удалось определить страницу серии.")
    data = await tvigle_data(http, TVIGLE + path, "productVideoInfo")
    # У части мультсериалов номер выпуска продолжает счёт предыдущих сезонов.
    absolute = movie.episode + sum(group[0] for n, group in groups.items() if n < movie.season)
    number = data.get("series")
    if number is None:
        match = SINGLE_EPISODE.search(data.get("name") or "")
        number = episode_numbers(match)[0] if match else None
    if (data.get("id") != item["id"] or data.get("group_id") != group_id
            or data.get("season") not in (None, movie.season) or number not in (movie.episode, absolute)
            or data.get("can_play") is not True or data.get("is_paid") is not False or data.get("is_soon")
            or data.get("content_provider") != "cloud" or not str(data.get("content_id")).isdecimal()):
        raise MovieError("У Tvigle нет открытой записи этой серии.")
    return await tvigle_files(http, data["content_id"])

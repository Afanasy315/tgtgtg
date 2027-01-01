import asyncio
import hashlib
import json
import subprocess
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import imageio_ffmpeg
import m3u8
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageText, SendVideo
from telethon import TelegramClient, errors

from moviebot import Movie, MovieError, Season, Track, Video, download, search, seasons, select_episode, variants
from moviebot.bot import Menu, MovieBot, video_attributes
from moviebot.local import Access, LocalMovieBot, Reply, TelegramSession
from moviebot.catalog import ARCHIVE, CHAIRS, CHAIRS_PARTS, MAIL, MIRONOV, MOSFILM, TVIGLE, archive_videos, match_recording
from moviebot.media import check_url, combine_parts, direct, hls_videos, playlist, read, run_mux, segments

BASE = ARCHIVE + "/sample/"


class Content(asyncio.StreamReader):
    async def iter_chunked(self, size):
        while data := await self.read(size):
            yield data


class Web:
    """Предопределённые сетевые ответы, включая переадресации и HTTP Range."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    @asynccontextmanager
    async def get(self, url, *, allow_redirects, headers=None):
        assert allow_redirects is False
        self.calls.append(url)
        value = self.pages[url] if url in self.pages else self.pages[url.split("?")[0]]
        if callable(value):
            value = value(headers)
        status, response_headers = 200, {}
        if isinstance(value, tuple):
            status, response_headers, value = value
        if isinstance(value, str):
            value = value.encode()
        content = Content()
        content.feed_data(value)
        content.feed_eof()
        yield SimpleNamespace(status=status, headers=response_headers, content=content,
                              content_type="application/octet-stream", content_length=len(value),
                              url=url, raise_for_status=lambda: None)


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_prefer_hd_when_first_recording_is_sd(self):
        film = Movie("Пример", "Кино Mail", MAIL + "/cinema/movies/1/", "2024")
        item = {"title": "Пример (2024) Дубляж", "category": {"id": 4}, "duration": 6000}
        matches = [dict(item, id=c*32) for c in "abc"]
        low = Video(BASE + "a", 360, 800)
        high = Video(BASE + "b", 816, 4100, width=1920)
        with patch("moviebot.catalog.rutube_search", AsyncMock(return_value=matches)), \
             patch("moviebot.catalog.rutube_videos", AsyncMock(side_effect=[[low], [high]])) as load:
            self.assertEqual(await variants(None, film, quick=True), [high])
            self.assertEqual(load.await_count, 2)

    async def test_tvigle_free_and_geo_restricted(self):
        def page(key, value):
            state = {"props": {"pageProps": {"fallback": {f'@"{key}",1,': value}}}}
            return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(state) + "</script>"

        item = {"kind": "film", "name": "Новый фильм", "slug": "film", "is_paid": False, "release_year_start": 2024}
        info = {"can_play": True, "content_provider": "cloud", "content_id": 17, "is_paid": False}
        files = {"video_files_size": {"mp4": {"360p": 12, "720p": 32}},
                 "videos": {"mp4": {"720p": "//cdn.tvigle.ru/full.mp4", "360p": "//cdn.tvigle.ru/low.mp4"}}}
        api = "https://cloud.tvigle.ru/api/play/video/17/"
        http = Web({TVIGLE + "/search/": page("search", {"results": [
            item, dict(item, is_paid=True, slug="paid"), dict(item, kind="series", slug="series")]}),
            TVIGLE + "/video/film/": page("productVideoInfo", info),
            api: json.dumps({"playlist": {"items": [files]}})})
        movie, = await search(http, "Новый фильм 2024")
        videos = await variants(http, movie)
        self.assertEqual([v.height for v in videos], [720, 360])
        self.assertEqual(videos[0].url, "https://cdn.tvigle.ru/full.mp4")
        http.pages[api] = json.dumps({"playlist": {"items": [dict(files, isGeoBlocked=True)]}})
        with self.assertRaisesRegex(MovieError, "ограничивает"):
            await variants(http, movie)
        http.pages[api] = '{"playlist":{"items":[]}}'
        with self.assertRaisesRegex(MovieError, "открытой"):
            await variants(http, movie)
        http.pages[movie.page] = page("productVideoInfo", dict(info, is_paid=True))
        with self.assertRaisesRegex(MovieError, "открытой"):
            await variants(http, movie)
        self.assertEqual(http.calls.count(api), 3)

    async def test_series_search_seasons_and_dubs(self):
        def page(data):
            return "window.__PRELOADED_STATE__SEARCH = " + json.dumps({"page_data": data}) + "; more()"

        url = MAIL + "/series_1_show/"
        record = {"name": "Пример", "year": {"name": "2024"}, "href": url, "duration": "1 ч. 5 мин."}
        video = {"id": "a" * 32, "title": "Пример 1 сезон 2 серия (озвучка Студия)", "duration": 3100,
                 "category": {"id": 5}}
        endpoint = "https://rutube.ru/api/play/options/"
        http = Web({
            MAIL + "/search/": page({"sections": [{"id": 1, "items": [dict(record, href="/cinema/movies/1/")]},
                                                  {"id": 20, "items": [record]}]}),
            url: page({"seasons": [{"season_num": n, "episode_total": {"count": c}}
                                    for n, c in [(2, 0), (1, 8), (3, 12)]]}),
            "https://rutube.ru/api/search/video/": json.dumps({"results": [
                dict(video, id="e"*32, title="Пример 1 сезон 1 серия"), video,
                dict(video, id="b"*32, title="Пример (2024) — S01E02 (Дубляж)"),
                dict(video, id="c"*32, title="Пример 1 сезон 2 серия (озвучка Другая)")]}),
            endpoint + "c"*32 + "/": json.dumps({"acl_access": {"allowed": False}}),
            BASE + "v.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=600000,RESOLUTION=640x360\nlow.m3u8\n"
        })
        for name in ("a", "b"):
            http.pages[endpoint + name*32 + "/"] = json.dumps({
                "duration": 3100000, "video_balancer": {"m3u8": BASE + "v.m3u8"}})
        for suffix in ("s01e02", "1 сезон 2 серия", "сезон 1 серия 2", "сериал 2 серия",
                       "сезон 1. серия 2", "1х02", "1x02", "S01.E02", "сериал 2 серию", "серия 2"):
            movie, = await search(http, "Пример 2024 " + suffix)
            self.assertEqual(movie.name, "Пример (2024) · S01E02")
            self.assertEqual(movie.duration, 3900)
        series, = await search(http, "Пример сериал")
        self.assertTrue(series.is_series)
        self.assertEqual(series.episode, 0)
        counts = await seasons(http, movie)
        self.assertEqual(counts, {1: Season(8), 3: Season(12)})
        with self.assertRaises(MovieError):
            select_episode(movie, counts, 1, 9)
        self.assertEqual(select_episode(movie, counts, 3, 1).episode, 1)
        videos = await variants(http, movie)
        self.assertEqual([v.edition for v in videos], ["озвучка Студия", "Дубляж"])
        self.assertFalse(any("e"*32 in u for u in http.calls))
        http.calls.clear()
        quick = await variants(http, movie, quick=True)
        self.assertEqual(quick, videos[:1])
        self.assertNotIn(endpoint + "b"*32 + "/?format=json&no_404=true", http.calls)
        with self.assertRaises(MovieError):
            await search(http, "Пример S01E00")

    def test_dont_substitute_another_film_or_episode(self):
        movie = Movie("Дюна", "Кино Mail", "", "2021", duration=9300)
        item = {"title": "Дюна (фильм, 2021) | Дубляж", "duration": 9350, "category": {"id": 4}, "id": "a"*32}
        self.assertEqual(match_recording(movie, item), "Дубляж")
        self.assertEqual(match_recording(movie, dict(item, title="Дюна | Dune (2021) Дубляж")), "Дубляж")
        for changes in ({"title": "Дюна 2 (2021)"}, {"title": "Дюна (2024)"}, {"duration": 207},
                        {"title": "Дюна (2021) разбор"}, {"is_locked": True}, {"is_paid": True}):
            self.assertIsNone(match_recording(movie, dict(item, **changes)))
        show = Movie("Дюна", "Кино Mail", "", "2000", True, season=1, episode=1)
        for tail in ("S01E11", "1 сезон 1-3 серия", "2 сезон 1 серия", "S01E01-E05", "S01E01 S01E02",
                     "Пророчество S01E01", "1 сезон 1 серия трейлер"):
            self.assertIsNone(match_recording(show, dict(item, title="Дюна " + tail, category={"id": 5})))
        second = select_episode(show, {2: Season(8, "2003")}, 2, 4)
        video = dict(item, title="Дюна (2003) — 2 сезон 4 серия (Дубляж)", category={"id": 5})
        self.assertEqual(match_recording(second, video), "Дубляж")
        self.assertIsNone(match_recording(second, dict(video, title="Дюна (2024) — 2 сезон 4 серия")))

    def test_episodes_in_general_and_children_categories(self):
        show = Movie("Кухня", "Кино Mail", "", "2012", True, season=1, episode=1, original="Kitchen")
        item = {"id": "e"*32, "duration": 1529, "title": "Кухня | Сезон 1 | Серия 1", "category": {"id": 13}}
        self.assertTrue(match_recording(show, item))
        self.assertTrue(match_recording(show, dict(item, title="Кухня. Сезон 1. Серия 1.")))
        for title in ("Кухня | Сезон 1 | Серия 1 - 5", "Кухня. Сезон 2. Серия 1", "Кухня 1 серия титры effect",
                      "Кухня 1 сезон 1 серия первые 5 минут", "Kitchen S1 E1, Lost in Adaptation",
                      "Кухня 1 и 2 серия", "Кухня Отеля Элеон, 1 сезон, 1 серия"):
            self.assertIsNone(match_recording(show, dict(item, title=title)), title)
        kids = Movie("Маша и Медведь", "Кино Mail", "", "2009", True, season=1, episode=1)
        cartoon = dict(item, title="Маша и Медведь, Первая встреча, 1 серия", category={"id": 42},
                       author={"name": kids.title}, is_official=True, duration=396)
        self.assertTrue(match_recording(kids, cartoon))
        self.assertIsNone(match_recording(kids, dict(cartoon, is_official=False)))
        self.assertIsNone(match_recording(select_episode(kids, {2: Season(8)}, 2, 1), cartoon))

    async def test_rank_group_and_fallback_to_same_release(self):
        name = "Кавказская пленница, или Новые приключения Шурика"
        primary = Movie(name, "Мосфильм", "/cinema/films/film/", "1966")
        other = Movie(name, "Tvigle", TVIGLE + "/video/film/", "1966")
        remake = Movie("Кавказская пленница!", "Кино Mail", MAIL + "/cinema/movies/2/", "2014")
        wrong = Movie("Частный детектив", "Мосфильм", "/cinema/films/other/", "1989")
        with patch("moviebot.catalog.mosfilm_search", AsyncMock(return_value=[wrong, primary])), \
             patch("moviebot.catalog.tvigle_search", AsyncMock(return_value=[other])), \
             patch("moviebot.catalog.mail_search", AsyncMock(return_value=[remake])):
            hits = await search(Web({}), "Кавказская пленница")
        self.assertEqual([m.year for m in hits], ["1966", "2014"])
        self.assertEqual(hits[0].alternatives, (other,))
        with patch("moviebot.catalog.mosfilm_videos", AsyncMock(side_effect=MovieError("Нет видео"))), \
             patch("moviebot.catalog.tvigle_videos", AsyncMock(return_value=[Video(BASE, 720, 12)])) as load:
            v, = await variants(None, hits[0], quick=True)
            load.assert_awaited_once_with(None, other)
            self.assertEqual(v.provider, "Tvigle")

    async def test_title_number_and_second_search_phrase(self):
        movie = Movie("Бегущий по лезвию 2049", "Кино Mail", MAIL + "/cinema/movies/1/", "2017")
        with patch("moviebot.catalog.mail_search", AsyncMock(return_value=[movie])) as lookup:
            self.assertEqual(await search(Web({}), movie.title), [movie])
            self.assertEqual(lookup.await_args.args[1:], ("бегущий по лезвию 2049", ""))
        hit = {"id": "b"*32, "title": movie.title + " (2017)", "category": {"id": 4}, "duration": 9000}
        with patch("moviebot.catalog.rutube_search", AsyncMock(side_effect=[[], [hit]])) as find, \
             patch("moviebot.catalog.rutube_videos", AsyncMock(return_value=[Video(BASE, 360, 12)])):
            self.assertTrue(await variants(None, movie, quick=True))
            self.assertEqual(find.await_args.args[1], movie.title)

    async def test_public_search_when_catalogs_are_down(self):
        endpoint = "https://rutube.ru/api/search/video/"
        item = {"id": "a"*32, "duration": 4400, "title": "Пример (2020)", "category": {"id": 4}}
        http = Web({endpoint: json.dumps({"results": [
            dict(item, title="Пример 2 (2020)"), dict(item, is_paid=True), item,
            dict(item, title="Пример (2021)", id="c"*32)]})})
        movie, = await search(http, "скачай Пример 2020")
        self.assertEqual((movie.name, movie.source), ("Пример (2020)", "Rutube"))
        with patch("moviebot.catalog.rutube_videos", AsyncMock(return_value=[Video(BASE, 360, 12)])) as get:
            await variants(http, movie)
            self.assertEqual(get.await_args.args[1], item["id"])
        http.pages[endpoint] = json.dumps({"results": [dict(item, title="Пример 1 сезон 2 серия")]})
        episode, = await search(http, "пример сериал 2 серию скачай")
        self.assertEqual(episode.name, "Пример · S01E02")
        self.assertFalse(episode.has_seasons)
        with self.assertRaises(MovieError):
            await search(http, "Пример S02E02")

    async def test_studio_finds_current_parts_in_order_or_single_full_video(self):
        movie = Movie("Мой фильм", "Мосфильм", "/cinema/films/film/", "1976")
        page = ''.join(f'<div data-value="episode{n}"></div>' for n in (1, 2))
        items = [dict(id=str(n)*32, title=f"Мой фильм, {n} серия (комедия, 1976 г.)",
                      author={"id": 25963146}) for n in (2, 1)]
        http = Web({movie.page: page})

        async def load(http, vid):
            return [Video(BASE, h, h, video_id=vid) for h in ([720, 360] if vid[0] == "1" else [360])]

        with patch("moviebot.catalog.rutube_search", AsyncMock(return_value=items)), \
             patch("moviebot.catalog.rutube_videos", load):
            both, = await variants(http, movie)
            self.assertEqual([v.video_id[0] for v in both.parts], ["1", "2"])
            self.assertEqual((both.height, both.size), (360, 720))
            items[:] = [dict(items[0], title="Мой фильм (драма, 1976 г.)")]
            single, = await variants(http, movie)
            self.assertFalse(single.parts)
            items[0].update(title="Мой фильм, 2 серия (драма, 1976 г.)", category={"id": 4}, duration=3100)
            with self.assertRaises(MovieError):
                await variants(http, movie)

    async def test_search_and_rutube(self):
        path = "/cinema/films/ruka/"
        video_id = "a" * 32
        root = "https://bl.rutube.ru/"
        http = Web({
            MOSFILM + "/cinema/films/": f'<a href="{path}" class="card-shiny catalog-list__card">'
            '<div class="card-shiny__title t-2_m">Бриллиантовая рука</div><span>1968</span></a>',
            MOSFILM + path: f'<div data-tab-src="https://rutube.ru/play/embed/{video_id}/"></div>',
            ARCHIVE + "/advancedsearch.php": '{"response":{"docs":[]}}',
            f"https://rutube.ru/api/play/options/{video_id}/": json.dumps({
                "video_balancer": {"m3u8": root + "index.m3u8"}, "duration": 100000,
                "captions": [{"langTitle": "Русский", "file": root + "s.srt", "format": "srt"}]}),
            root + "index.m3u8": '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nv.m3u8\n'
                                  '#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nmirror.m3u8\n',
        })
        results = await search(http, "Бриллиантовая рука (1968)")
        self.assertEqual(results, [Movie("Бриллиантовая рука", "Мосфильм", path, "1968")])
        videos = await variants(http, results[0])
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0].size, 10_000_000)
        self.assertEqual(videos[0].subs[0].name, "Русский")
        self.assertEqual(videos[0].url, root + "v.m3u8")

    async def test_archive_queries_and_files(self):
        endpoint = ARCHIVE + "/advancedsearch.php"
        doc = {"title": "The General", "identifier": "general", "year": 1926}
        http = Web({endpoint: json.dumps({"response": {"docs": [doc, doc]}})})
        hits = await search(http, 'The General " 1926')
        self.assertEqual(len(hits), 1)
        q = parse_qs(urlsplit(http.calls[0]).query)["q"][0]
        self.assertIn('title:"the general"', q)
        self.assertIn("year:1926", q)
        self.assertEqual(hits[0].name, "The General (1926)")
        files = [{"name": "a film.mp4", "size": "70", "height": "720"},
                 {"name": "Notes.ru.srt"}, {"name": "../private.mp4", "size": "1"},
                 {"name": "restricted.mp4", "private": True, "size": "2"}]
        video, = archive_videos("general", {"files": files})
        self.assertIn("a%20film.mp4", video.url)
        self.assertEqual(video.subs[0].name, "Notes.ru")
        with self.assertRaises(MovieError):
            archive_videos("x", {"is_dark": True, "files": files})

    async def test_rejects_bad_redirects_and_manifests(self):
        for u in ("http://archive.org/v", "https://archive.org.example.com/", "https://127.0.0.1/",
                  "https://x@archive.org/v", "https://archive.org:3000/", "file:///etc/passwd"):
            with self.subTest(u=u), self.assertRaises(MovieError):
                check_url(u)
        fake = Web({BASE: (302, {"Location": "http://localhost/internal"}, b"")})
        with self.assertRaises(MovieError):
            await read(fake, BASE)
        self.assertEqual(fake.calls, [BASE])
        with self.assertRaises(MovieError):
            await playlist(Web({BASE: '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"'}), BASE)
        for line in ("", "#EXT-X-BYTERANGE:10@0\n#EXT-X-ENDLIST", "#EXT-X-GAP\n#EXT-X-ENDLIST"):
            data = "#EXTM3U\n#EXTINF:1,\n" + line.replace("#EXT-X-ENDLIST", "") + "part.ts\n"
            if line:
                data += "#EXT-X-ENDLIST\n"
            with self.assertRaises(MovieError):
                segments(m3u8.loads(data, uri=BASE))


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    async def test_two_part_feature(self):
        http = Web({})
        for title in ("12 стульев", "Двенадцать стульев"):
            self.assertEqual(await search(http, title), [MIRONOV, CHAIRS])
        self.assertEqual(await search(http, "12 стульев 1971"), [CHAIRS])
        self.assertEqual(await search(http, "12 стульев с Мироновым"), [MIRONOV])
        with patch("moviebot.catalog.mail_search", AsyncMock(return_value=[
                Movie("12 стульев", "Кино Mail", MAIL + "/cinema/movies/12/", "1971"),
                Movie("12 стульев", "Кино Mail", MAIL + "/series_12/", "1977", True)])):
            hits = await search(http, "12 стульев")
            self.assertEqual([m.year for m in hits], ["1976", "1971", "1977"])
        for i, vid in enumerate(CHAIRS_PARTS, 1):
            master = BASE + f"{i}.m3u8"
            http.pages[f"https://rutube.ru/api/play/options/{vid}/"] = json.dumps({
                "duration": 1000, "video_balancer": {"m3u8": master}})
            http.pages[master] = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=70000,RESOLUTION=160x90\nv.m3u8\n"
        video, = await variants(http, CHAIRS, quick=True)
        self.assertEqual([v.video_id for v in video.parts], list(CHAIRS_PARTS))
        self.assertEqual(video.size, 17500)
        parts = []
        for n, tone in enumerate(("red", "blue")):
            path = self.root / f"input{n}.mp4"
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error",
                            "-f", "lavfi", "-i", f"color={tone}:s=160x90:r=10",
                            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1",
                            "-c:v", "libx264", "-c:a", "aac", str(path)], check=True)
            url = BASE + path.name
            http.pages[url] = path.read_bytes()
            parts.append(Video(url, 90, path.stat().st_size))
        dest = self.root / "both.mp4"
        with patch("moviebot.media.run_mux", wraps=run_mux) as mux:
            await download(http, Video(BASE, 90, video.size, parts=tuple(parts)), dest)
            self.assertNotIn("-filter_complex", mux.await_args.args[1])
        info, = await asyncio.to_thread(video_attributes, dest)
        self.assertAlmostEqual(info.duration, 2, delta=.15)
        self.assertEqual(http.calls[-2:], [p.url for p in parts])

    async def test_mixed_audio_profiles_are_reencoded(self):
        with patch("moviebot.media.aac_format", side_effect=[(b"44100", b"stereo"), None]), \
             patch("moviebot.media.run_mux", new_callable=AsyncMock) as mux:
            await combine_parts(self.root, 2)
            self.assertIn("-filter_complex", mux.await_args.args[1])

    async def test_retry_interrupted_http_read(self):
        values = [asyncio.TimeoutError(), b"finished"]

        def respond(headers):
            value = values.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

        http = Web({BASE: respond})
        with patch("moviebot.media.asyncio.sleep", AsyncMock()):
            self.assertEqual(await read(http, BASE), (b"finished", BASE))
        self.assertEqual(http.calls, [BASE, BASE])

    async def test_ranges_checked_and_fallback(self):
        data = bytes(range(67))

        def ranges(headers):
            start, end = map(int, headers["Range"][6:].split("-"))
            return 206, {"Content-Range": f"bytes {start}-{end}/{len(data)}"}, data[start:end+1]

        v = Video(BASE, 180, len(data), sha1=hashlib.sha1(data).hexdigest())
        with patch("moviebot.media.MIB", 4), patch("moviebot.media.RANGE_SIZE", 10):
            for i, source in enumerate((ranges, data)):
                http = Web({BASE: source})
                file = self.root / str(i)
                await direct(http, v, file, 100, 3, None)
                self.assertEqual(file.read_bytes(), data)
                self.assertEqual(len(http.calls), 7 if not i else 1)
            with self.assertRaisesRegex(MovieError, "диапазон"):
                await direct(Web({BASE: (206, {}, data)}), v, self.root / "bad", 100, 3, None)
            with self.assertRaisesRegex(MovieError, "сумма"):
                await direct(Web({BASE: data[::-1]}), v, self.root / "changed", 100, 3, None)

    async def test_no_partial_files_or_overwrites(self):
        out = self.root / "movie.mp4"
        for value in (b"123", b"X" * 11):
            with self.assertRaises(MovieError):
                await download(Web({BASE: value}), Video(BASE, 180, 8), out, limit=10)
            self.assertEqual(list(self.root.iterdir()), [])
        out.write_bytes(b"previous")
        with self.assertRaises(MovieError):
            await download(Web({}), Video(BASE, 180, 5), out)
        self.assertEqual(out.read_bytes(), b"previous")

    async def test_hls_mux_selected_audio_and_subs(self):
        await asyncio.to_thread(self.make_video)
        pl = m3u8.loads(
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Other",URI="skip.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Dub",URI="dub.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="Русский",URI="ru.vtt"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=80000,RESOLUTION=160x90,AUDIO="a",SUBTITLES="s"\nv.m3u8\n',
            uri=BASE + "master.m3u8")
        video, = hls_videos(pl, 2)
        self.assertEqual([t.name for t in video.audio], ["Other", "Dub"])
        files = {BASE + p.name: p.read_bytes() for p in self.root.iterdir()}
        files[BASE + "ru.vtt"] = "WEBVTT\n\n00:00:00.100 --> 00:00:01.000\nПример\n"
        http = Web(files)
        out = await download(http, video, self.root / "result.mp4", audio=1, sub=0)
        self.assertNotIn(BASE + "skip.m3u8", http.calls)
        info, = await asyncio.to_thread(video_attributes, out)
        self.assertEqual((info.w, info.h), (160, 90))
        self.assertAlmostEqual(info.duration, 2, delta=0.2)
        p = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", str(out),
                            "-map", "0:s:0", "-f", "srt", "-"], capture_output=True, check=True)
        self.assertIn("Пример", p.stdout.decode())
        self.assertIn("Audio: aac", p.stderr.decode())
        rendered = await download(http, video, self.root / "rendered.mp4", audio=1, sub=0, burn=True)
        p = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", str(rendered),
                            "-f", "null", "-"], capture_output=True, check=True)
        self.assertIn("Video: h264", p.stderr.decode())
        self.assertNotIn("Subtitle:", p.stderr.decode())

    async def test_hls_retries_matching_resolution_mirror(self):
        await asyncio.to_thread(self.make_video)
        pl = m3u8.loads('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=80000,RESOLUTION=160x90\nbroken.m3u8\n'
                         '#EXT-X-STREAM-INF:BANDWIDTH=80000,RESOLUTION=160x90\nv.m3u8\n',
                         uri=BASE + "master.m3u8")
        video, = hls_videos(pl, 2)
        self.assertEqual(video.resolution, "160×90")
        files = {BASE + p.name: p.read_bytes() for p in self.root.iterdir()}
        files[BASE + "broken.m3u8"] = Mock(side_effect=asyncio.TimeoutError)
        http = Web(files)
        with patch("moviebot.media.asyncio.sleep", AsyncMock()):
            path = await download(http, video, self.root / "mirror.mp4")
        info, = await asyncio.to_thread(video_attributes, path)
        self.assertEqual((info.w, info.h), (160, 90))
        self.assertEqual(http.calls[:3], [BASE + "broken.m3u8"] * 2 + [BASE + "v.m3u8"])

    def make_video(self):
        for name, source, flags in [
            ("v", "testsrc2=size=160x90:rate=10", ["-c:v", "libx264", "-g", "10"]),
            ("dub", "anullsrc=sample_rate=44100:channel_layout=stereo", ["-c:a", "aac"]),
        ]:
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
                            "-i", source, "-t", "2", *flags, "-f", "hls", "-hls_list_size", "0",
                            "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", name + "-init.mp4",
                            "-hls_time", "1", name + ".m3u8"], cwd=self.root, check=True)


class Message:
    id = 42

    async def edit(self, text, *, buttons, **kwargs):
        self.text = text
        self.buttons = buttons or []
        if buttons:
            bytes(TelegramClient.build_reply_markup(buttons))

    def key(self, label):
        return next(b.type.data for row in self.buttons for b in row if label in b.text)


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.msg = Message()
        self.client = SimpleNamespace(send_file=AsyncMock(return_value=SimpleNamespace(media="stored-video")))
        self.bot = MovieBot(self.client, None, {7})
        self.event = SimpleNamespace(is_private=True, sender_id=7, raw_text="тест", message_id=42,
                                     respond=AsyncMock(return_value=self.msg), answer=AsyncMock())
        self.film = Movie("Фильм", "Archive", "test", "1950")
        self.versions = [Video(BASE, 1080, 3000 * 1024 * 1024), Video(
            BASE, 720, 1, audio=(Track("Original"), Track("Дубляж")),
            subs=tuple(Track(f"Субтитры {n}") for n in range(10)))]
        for key, val in [("DATA", Path(tmp.name)), ("search", AsyncMock(return_value=[self.film])),
                         ("variants", AsyncMock(return_value=self.versions)), ("video_attributes", lambda p: [])]:
            mocked = patch("moviebot.bot." + key, val)
            mocked.start()
            self.addCleanup(mocked.stop)

    async def click(self, label):
        self.event.data = self.msg.key(label)
        await self.bot.click(self.event)

    async def test_local_search_requires_click_and_saves_selected_movie(self):
        other = Movie("Второй вариант", "Archive", "other", "1952")
        raw = SimpleNamespace(message_id=42, edit_text=AsyncMock())
        self.event.respond.return_value = Reply(raw)
        client = SimpleNamespace(send_video=AsyncMock())
        bot = LocalMovieBot(client, None, {7})

        async def save(http, video, path, **kwargs):
            path.write_bytes(b"video")
            return path

        with tempfile.TemporaryDirectory() as folder, patch("moviebot.local.DOWNLOADS", Path(folder)), \
             patch("moviebot.bot.search", AsyncMock(return_value=[self.film, other])), \
             patch("moviebot.bot.variants", AsyncMock(return_value=self.versions)) as resolve, \
             patch("moviebot.local.download", AsyncMock(side_effect=save)) as load:
            await bot.message(self.event)
            resolve.assert_not_awaited()
            load.assert_not_awaited()
            rows = raw.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertIn(other.title, rows[1][0].text)
            self.event.data = rows[1][0].callback_data.encode()
            await bot.click(self.event)
            resolve.assert_awaited_once_with(None, other, quick=True)
            load.assert_awaited_once()
            self.assertTrue(bot.menus[7].saved.is_file())
            self.assertIn(other.title, bot.menus[7].saved.name)
            client.send_video.assert_awaited_once()
            await bot.click(self.event)
            self.assertEqual(load.await_count, 1)

    async def test_local_access_is_private(self):
        with tempfile.TemporaryDirectory() as tmp, patch("moviebot.local.DATA", Path(tmp)):
            access = Access(123, set())
            code = access.invite.read_text()
            self.assertFalse(access.claim(99, "/start"))
            self.assertFalse(access.claim(99, "/start abc"))
            self.assertTrue(access.claim(7, "/start " + code))
            self.assertFalse(access.claim(99, "/start " + code))
            self.assertEqual(Access(123, set()).allowed, {7})
            self.assertEqual(Access(123, {9}).allowed, {9})

    async def test_telegram_retries_edits_but_never_resends_video(self):
        session = TelegramSession()
        connector = Mock()
        edit = EditMessageText(chat_id=7, message_id=42, text="Готово")
        upload = SendVideo(chat_id=7, video="file-id")
        with patch.object(session, "create_session", AsyncMock(return_value=SimpleNamespace(connector=connector))), \
             patch("moviebot.local.asyncio.sleep", AsyncMock()), \
             patch.object(AiohttpSession, "make_request", AsyncMock(side_effect=[
                 TelegramNetworkError(method=edit, message="offline"), True,
                 TelegramNetworkError(method=upload, message="offline")])) as send:
            self.assertTrue(await session.make_request(None, edit))
            with self.assertRaises(TelegramNetworkError):
                await session.make_request(None, upload)
            self.assertEqual(send.await_count, 3)
            self.assertEqual(connector.clear_dns_cache.call_count, 2)

    async def test_auto_retry_quality_then_another_recording_without_double_send(self):
        first = [Video(BASE + f"{h}.mp4", h, 10, video_id="a"*32) for h in (720, 480)]
        backup = Video(BASE + "b.mp4", 360, 10, video_id="b"*32)
        with patch("moviebot.bot.variants", AsyncMock(side_effect=[first, [backup]])) as resolve, \
             patch("moviebot.bot.download", AsyncMock(side_effect=[
                 asyncio.TimeoutError(), MovieError("Нет файла"), Path("ok.mp4")])) as load:
            await self.bot.message(self.event)
            await self.click("⬇")
            self.assertEqual([a.args[1].height for a in load.await_args_list], [720, 480, 360])
            self.assertEqual(resolve.await_args.kwargs["exclude"], {"a"*32})
            self.assertEqual(resolve.await_args.args[1], self.film)
            self.client.send_file.assert_awaited_once()
            self.assertEqual(self.client.send_file.await_args.kwargs["caption"], "🎬 " + self.film.name)

    async def test_manual_settings_never_changed_on_error(self):
        with patch("moviebot.bot.download", AsyncMock(side_effect=MovieError("Обрыв"))) as load:
            await self.select()
            await self.click("Получить")
            load.assert_awaited_once()
            self.assertEqual(load.await_args.kwargs["sub"], 7)
            self.client.send_file.assert_not_awaited()

    async def test_local_large_video_can_be_saved(self):
        bot = LocalMovieBot(SimpleNamespace(send_video=AsyncMock()), None, {7})
        big = self.versions[0]

        async def save(http, video, path, **kwargs):
            self.assertGreaterEqual(kwargs["limit"], big.size)
            with path.open("wb") as f:
                f.truncate(50_000_000)
            return path

        with tempfile.TemporaryDirectory() as folder, patch("moviebot.local.DOWNLOADS", Path(folder)), \
             patch("moviebot.bot.variants", AsyncMock(return_value=[big])), \
             patch("moviebot.local.download", AsyncMock(side_effect=save)) as load:
            await bot.message(self.event)
            self.event.data = self.msg.key("⬇")
            await bot.click(self.event)
            load.assert_awaited_once()
            self.assertIn(b"parts", bot.menus[7].actions)
            self.assertTrue(bot.menus[7].saved.is_file())
            bot.client.send_video.assert_not_awaited()

    def test_highest_local_resolution_and_separate_telegram_limit(self):
        versions = [Video(BASE, h, size * 1024**2, width=w)
                    for w, h, size in [(848, 360, 1252), (1920, 816, 4056), (1280, 544, 2034)]]
        menu = Menu(self.msg, [self.film], videos=versions, local=True)
        menu.choose_edition("")
        self.assertEqual(menu.video.resolution, "1920×816")
        self.assertTrue(menu.can_download)
        menu.local = False
        menu.choose_edition("")
        self.assertEqual(menu.video.resolution, "848×360")
        menu.videos = [Video(BASE, 720, 10), Video(BASE, 1080, 50)]
        menu.choose_edition("")
        self.assertEqual(menu.video.height, 1080)

    async def test_next_episode_auto_uses_best_available_again(self):
        show = Movie("Пример", "Кино Mail", MAIL + "/series_1_show/", "2024", True)
        low = Video(BASE, 360, 500)
        high = Video(BASE, 1080, 3500 * 1024**2)
        menu = Menu(self.msg, [show], videos=[low], season=1, counts={1: Season(3)},
                    local=True, automatic=True)
        with patch("moviebot.bot.variants", AsyncMock(return_value=[high, low])):
            await menu.open_episode(None, 2, quick=True)
            self.assertEqual(menu.video, high)
            menu.automatic = False
            menu.quality = 1
            await menu.open_episode(None, 3)
            self.assertEqual(menu.video, low)

    async def select(self):
        await self.bot.message(self.event)
        await self.click("⚙")
        await self.click("Озвучка")
        await self.click("Дубляж")
        await self.click("Субтитры")
        await self.click("Ещё")
        await self.click("Субтитры 7")
        self.assertIn("720p", self.msg.text)
        self.assertIn("Дубляж", self.msg.text)
        self.assertIn("Субтитры 7", self.msg.text)

    async def test_menu_upload_cache_and_expired_file(self):
        with patch("moviebot.bot.download", new_callable=AsyncMock) as fetch:
            fetch.return_value = Path("movie.mp4")
            await self.select()
            await self.click("Получить")
            self.assertEqual(fetch.await_args.kwargs["audio"], 1)
            self.assertEqual(fetch.await_args.kwargs["sub"], 7)
            await self.select()
            await self.click("Получить")
            self.assertEqual(self.client.send_file.await_args.args, (7, "stored-video"))
            self.assertEqual(fetch.await_count, 1)
            self.client.send_file.side_effect = [errors.FileReferenceExpiredError(None), SimpleNamespace(media="new")]
            await self.select()
            await self.click("Получить")
            self.assertEqual(fetch.await_count, 2)

    async def test_private_and_stale(self):
        self.event.sender_id = 9
        await self.bot.message(self.event)
        self.assertFalse(self.bot.menus)
        self.event.sender_id = 7
        await self.bot.message(self.event)
        self.event.message_id = 41
        await self.click("⬇")
        self.event.answer.assert_awaited_once()
        self.client.send_file.assert_not_awaited()

    async def test_series_navigation_edition_and_cache(self):
        show = Movie("Пример", "Кино Mail", MAIL + "/series_1_show/", "2024", True)
        self.event.raw_text = "/get Пример"
        versions = [Video(BASE, h, 100, audio=(Track(label),), subs=(Track("Русский"),), edition=label)
                    for label in ("Студия", "Дубляж") for h in (720, 360)]
        with patch("moviebot.bot.search", AsyncMock(return_value=[show])), \
             patch("moviebot.bot.seasons", AsyncMock(return_value={1: Season(3), 4: Season(9)})), \
             patch("moviebot.bot.variants", AsyncMock(return_value=versions)) as resolve, \
             patch("moviebot.bot.download", AsyncMock(return_value=Path("series.mp4"))) as fetch:
            await self.bot.message(self.event)
            resolve.assert_not_awaited()
            await self.click("Пример")
            await self.click("Сезон 4")
            await self.click("Ещё")
            await self.click("⚙")
            self.assertIn("S04E07", self.msg.text)
            self.assertEqual(resolve.await_args.args[1].season, 4)
            await self.click("Озвучка")
            await self.click("Дубляж")
            await self.click("Качество")
            await self.click("360p")
            await self.click("Субтитры")
            await self.click("Русский")
            self.assertIn("Дубляж", self.msg.text)
            self.assertIn("360p", self.msg.text)
            await self.click("Получить")
            self.assertEqual(fetch.await_args.args[1], versions[-1])
            await self.click("Следующая")
            self.assertIn("S04E08", self.msg.text)
            self.assertIn("360p", self.msg.text)
            self.assertIn("Дубляж", self.msg.text)
            self.assertIn("Русский", self.msg.text)
            await self.click("Получить")
            await self.click("Следующая")
            self.assertIn("S04E09", self.msg.text)
            await self.click("Получить")
            self.assertEqual(fetch.await_count, 3)
            self.assertNotIn(b"episode:9", self.bot.menus[7].actions)
            await self.click("К сериям")
            await self.click("Серия 8")
            self.assertEqual(fetch.await_count, 3)
            await self.click("К сериям")
            await self.click("К сезонам")
            await self.click("Сезон 1")
            await self.click("⚙")
            self.assertIn("S01E01", self.msg.text)

    async def test_episode_unavailable_keeps_navigation(self):
        show = Movie("Пример", "Кино Mail", MAIL + "/series_1_show/", "2024", True, season=1, episode=2)
        with patch("moviebot.bot.search", AsyncMock(return_value=[show])), \
             patch("moviebot.bot.seasons", AsyncMock(return_value={1: Season(4)})), \
             patch("moviebot.bot.variants", AsyncMock(side_effect=[MovieError("Нет записи"), self.versions])):
            await self.bot.message(self.event)
            await self.click("⬇")
            self.assertNotIn("Нет записи", self.msg.text)
            self.assertIn("Выберите серию", self.msg.text)
            self.event.data = b"episode:2"
            await self.bot.click(self.event)
            self.assertIn("S01E03", self.msg.text)

    async def test_oversize_direct_link_and_burn_button(self):
        await self.select()
        await self.click("Вшить")
        self.assertIn("в кадре", self.msg.text)
        await self.click("Качество")
        await self.click("1080p")
        self.assertIn("Больше 2000", self.msg.text)
        self.assertNotIn(b"send", self.bot.menus[7].actions)
        self.assertTrue(any(button.text == "Скачать исходный файл" for row in self.msg.buttons for button in row))

    async def test_cancel(self):
        self.event.raw_text = "/get фильм"
        entered = asyncio.Event()

        async def wait(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch("moviebot.bot.download", wait):
            await self.bot.message(self.event)
            task = asyncio.create_task(self.click("⬇"))
            await asyncio.wait_for(entered.wait(), 2)
            self.event.raw_text = "/cancel"
            await self.bot.message(self.event)
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(self.bot.busy)
            self.assertFalse(self.bot.menus)
            self.client.send_file.assert_not_awaited()

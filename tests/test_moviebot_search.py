import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from moviebot import Movie, Season, Video, search, seasons, select_episode, variants
from moviebot.bot import Menu, MovieBot
from moviebot.catalog import MAIL, TVIGLE, mail_search, ranked_results, suggested_title, tvigle_data
from moviebot.local import LocalMovieBot, Reply, progress_text, saved_video


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_mail_sections_and_one_offline(self):
        async def data(http, url):
            kind = int(parse_qs(urlsplit(url).query)["ent"][0])
            if kind == 20:
                raise TimeoutError()
            records = [{"name": f"Кино {n}", "href": f"/cinema/movies/{n}/"} for n in range(11)]
            return {"sections": [{"id": kind, "items": records}]}

        with patch("moviebot.catalog.mail_data", data):
            films = await mail_search(None, "кино", "")
            self.assertEqual(len(films), 11)
            self.assertEqual(films[-1].title, "Кино 10")

    async def test_typo_uses_consensus_and_keeps_episode(self):
        items = [{"id": "a"*32, "title": "Гарри Поттер и Тайная комната"},
                 {"id": "b"*32, "title": "Гарри Поттер (2026)"}]
        self.assertEqual(suggested_title("гари потер", items), "гарри поттер")
        self.assertIsNone(suggested_title("гари потер", items[:1]))
        self.assertIsNone(suggested_title("гарри поттер 2", items))
        show = Movie("Гарри Поттер", "Кино Mail", MAIL + "/series_1/", "2026", True)
        with patch("moviebot.catalog.tvigle_search", AsyncMock(return_value=[])), \
             patch("moviebot.catalog.mail_search", AsyncMock(side_effect=[[], [show]])), \
             patch("moviebot.catalog.rutube_search", AsyncMock(return_value=items)):
            result, = await search(None, "Гари потер S01E03")
            self.assertEqual((result.title, result.season, result.episode), (show.title, 1, 3))

    async def test_tv_series_merged_by_year_with_episode_kept(self):
        mail = Movie("Кухня", "Кино Mail", MAIL + "/series_1/", "2012", True, rating=7.5)
        tv = Movie("Кухня", "Tvigle", TVIGLE + "/video/test/", "2012", True)
        film = Movie("Кухня", "Кино Mail", MAIL + "/cinema/movies/1/", "2024")
        series, other = ranked_results([film, mail, tv], set(), "кухня")
        self.assertEqual(other, film)
        self.assertEqual(series.alternatives, (tv,))
        with patch("moviebot.catalog.series_seasons", AsyncMock(return_value={1: Season(5)})), \
             patch("moviebot.catalog.mail_data", AsyncMock(return_value={
                 "seasons": [{"season_num": 1, "episode_total": {"count": 3}, "year": "2012"}]})), \
             patch("moviebot.catalog.episode_videos", AsyncMock(return_value=[Video("url", 720, 22)])) as get:
            counts = await seasons(None, series)
            self.assertEqual(counts[1], Season(5, "2012"))
            result, = await variants(None, select_episode(series, counts, 1, 4))
            self.assertEqual(result.provider, "Tvigle")
            picked = get.await_args.args[1]
            self.assertEqual((picked.page, picked.season, picked.episode), (tv.page, 1, 4))

    async def test_tv_listing_cache_is_short_and_excludes_playback(self):
        http = AsyncMock()
        data = {'@"productInfo",1,': {"name": "Кино"}, '@"productVideos",1,': {"count": 4},
                '@"productVideoInfo",1,': {"can_play": True}}
        page = '<script id="__NEXT_DATA__">' + json.dumps({"props": {"pageProps": {"fallback": data}}})
        with patch("moviebot.catalog.text", AsyncMock(side_effect=["", page, page])) as fetch, \
             patch("moviebot.catalog.asyncio.sleep", AsyncMock()):
            await tvigle_data(http, TVIGLE, "productInfo")
            self.assertEqual(await tvigle_data(http, TVIGLE, "productVideos"), {"count": 4})
            self.assertEqual(fetch.await_count, 2)
            await tvigle_data(http, TVIGLE, "productVideoInfo")
            self.assertEqual(fetch.await_count, 3)

    async def test_filter_history_and_fast_reply(self):
        msg = SimpleNamespace(message_id=42, edit_text=AsyncMock())
        raw = SimpleNamespace(message_id=1, answer=AsyncMock(return_value=msg))
        event = SimpleNamespace(is_private=True, sender_id=7, raw_text="Кухня", answer=AsyncMock(),
                                message_id=42, respond=AsyncMock(return_value=Reply(msg)),
                                fast_reply=lambda: Reply(raw, new=True))
        bot = LocalMovieBot(None, None, {7, 8})
        films = [Movie("Кухня", "Кино Mail", "film", "2024"),
                 Movie("Кухня", "Кино Mail", "show", "2012", True)]
        with patch("moviebot.bot.search", AsyncMock(return_value=films)) as find:
            await bot.message(event)
            raw.answer.assert_awaited_once()
            self.assertEqual(bot.menus[7].message.id, 42)
            for category, expected in [("series", films[1:]), ("films", films[:1]), ("all", films)]:
                event.data = f"filter:{category}".encode()
                await bot.click(event)
                self.assertEqual(bot.menus[7].hits, expected)
            event.raw_text = "/recent"
            await bot.message(event)
            event.data = b"recent:0"
            await bot.click(event)
            self.assertEqual(bot.menus[7].hits, films)
            self.assertNotIn(8, bot.history)
            find.assert_awaited_once()
            await bot.message(event)
            event.data = b"clear_recent"
            await bot.click(event)
            self.assertNotIn(7, bot.history)

    async def test_cache_expiry_and_empty_results(self):
        bot = MovieBot(None, None, set())
        with patch("moviebot.bot.search", AsyncMock(side_effect=[[], [1], [2]])) as lookup, \
             patch("moviebot.bot.monotonic", side_effect=[0, 1, 1, 2, 602, 602]):
            self.assertEqual(await bot.lookup("Ёлки"), [])
            self.assertEqual(await bot.lookup("Ёлки"), [1])
            self.assertEqual(await bot.lookup("елки"), [1])
            self.assertEqual(await bot.lookup("ёлки"), [2])
            self.assertEqual(lookup.await_count, 3)

    def test_saved_video_bound_to_file_user_and_quality(self):
        menu = Menu(None, [Movie("Кино", "Archive", "film")], videos=[
            Video("url", 1080, 10), Video("url", 720, 8)])
        with tempfile.TemporaryDirectory() as folder, patch("moviebot.local.DOWNLOADS", Path(folder)):
            path = Path(folder) / "Кино.mp4"
            path.write_bytes(b"abc")
            saved_video(7, menu, path)
            self.assertEqual(saved_video(7, menu), path)
            self.assertIsNone(saved_video(8, menu))
            menu.quality = 1
            self.assertIsNone(saved_video(7, menu))
            menu.quality = 0
            path.write_bytes(b"changed")
            self.assertIsNone(saved_video(7, menu))
            self.assertIn("25%", progress_text(menu, 1, 4, 20))
            self.assertIn("1 мин", progress_text(menu, 1, 4, 20))

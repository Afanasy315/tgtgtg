import unittest
from unittest.mock import AsyncMock, patch

from moviebot import Movie, MovieError, Season, select_episode
from moviebot.catalog import TVIGLE
from moviebot.tvigle import episode_videos, series_hits, series_seasons


class TvigleSeriesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.show = Movie("Сериал", "Tvigle", TVIGLE + "/video/show/", "2024", True)

    def test_free_series_only(self):
        item = dict(name=self.show.title, slug="show", kind="series", is_paid=False,
                    videos_count=2, release_year_start=2024)
        data = {"results": [item] + [dict(item, **changes) for changes in (
            {"kind": "cartoon", "videos_count": 1}, {"kind": "film"}, {"is_paid": True},
            {"is_paid": None}, {"is_soon": True}, {"is_start": True}, {"slug": "../other"},
            {"videos_count": 0}, {"release_year_start": 2022}, {"name": "Другая история"})]}
        self.assertEqual(series_hits(data, "сериал", "2024"), [self.show])

    async def test_single_season_and_episode_without_number_in_metadata(self):
        info = dict(is_paid=False, videos_count=3, groups=[])
        listing = {"results": [{"id": 1}, {"id": 2, "full_slug": "/video/show/episode-2/"}]}
        episode = dict(id=2, name="Сериал Серия 2", can_play=True, is_paid=False,
                       content_id=123, content_provider="cloud", series=None, season=None)
        with patch("moviebot.catalog.tvigle_data", AsyncMock(side_effect=[info, info, listing, episode])) as load, \
             patch("moviebot.catalog.tvigle_files", AsyncMock(return_value=["mp4"])) as files:
            counts = await series_seasons(None, self.show)
            self.assertEqual(counts, {1: Season(3)})
            selected = select_episode(self.show, counts, 1, 2)
            self.assertEqual(await episode_videos(None, selected), ["mp4"])
            self.assertEqual(load.await_args.args[1], self.show.page + "episode-2/")
            files.assert_awaited_once_with(None, 123)

    async def test_grouped_seasons_with_absolute_numbers(self):
        info = dict(is_paid=False, groups=[
            dict(id=i, slug=f"s{i}", season_name=f"Сезон {i}", videos_count=10) for i in (2, 1)])
        listing = {"results": [{"id": 26, "group_id": 2, "full_slug": "/video/show/s2/episode-11/"}]}
        episode = dict(id=26, group_id=2, season=2, series=11, can_play=True, is_paid=False,
                       content_id=456, content_provider="cloud")
        with patch("moviebot.catalog.tvigle_data", AsyncMock(side_effect=[info, info, listing, episode])) as load, \
             patch("moviebot.catalog.tvigle_files", AsyncMock(return_value=["mp4"])) as files:
            counts = await series_seasons(None, self.show)
            self.assertEqual(list(counts), [1, 2])
            selected = select_episode(self.show, counts, 2, 1)
            self.assertEqual(await episode_videos(None, selected), ["mp4"])
            self.assertEqual(load.await_args_list[2].args[1:], (self.show.page + "s2/", "productGroupVideos"))
            files.assert_awaited_once_with(None, 456)

    async def test_no_restricted_or_wrong_episode(self):
        selected = select_episode(self.show, {1: Season(1)}, 1, 1)
        info = dict(is_paid=False, videos_count=1)
        listing = {"results": [{"id": 1, "full_slug": "/video/show/one/"}]}
        episode = dict(id=1, season=1, series=1, can_play=True, is_paid=False, content_id=77,
                       content_provider="cloud")
        for changes in ({"is_paid": True}, {"is_soon": True}, {"can_play": False}, {"id": 2},
                        {"season": 2}, {"series": 2}, {"content_provider": "external"}):
            with self.subTest(changes=changes), \
                 patch("moviebot.catalog.tvigle_data", AsyncMock(side_effect=[info, listing, dict(episode, **changes)])), \
                 patch("moviebot.catalog.tvigle_files", AsyncMock()) as files:
                with self.assertRaises(MovieError):
                    await episode_videos(None, selected)
                files.assert_not_awaited()

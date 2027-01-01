import unittest
from unittest.mock import AsyncMock

from moviebot import Movie, Season
from moviebot.bot import Menu, PAGE


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_titles_match_short_numbered_buttons_across_pages(self):
        prefix = "Невероятные приключения капитана и его команды на далёком острове "
        films = [Movie(prefix + str(i), "Archive", str(i), "1971") for i in range(PAGE)]
        series = Movie(prefix + "Возвращение", "Кино Mail", "/series_1/", "2023", True)
        episode = Movie(series.title, series.source, series.key, series.year, True, season=2, episode=11)
        menu = Menu(AsyncMock(), films + [series, episode])

        await menu.listing("film")
        edit = menu.message.edit.await_args
        self.assertIn(f"1. {films[0].name}", edit.args[0])
        self.assertIn(f"{PAGE}. {films[-1].name}", edit.args[0])
        self.assertNotIn(series.name, edit.args[0])
        self.assertIn(b"film@1", menu.actions)
        button, settings = edit.kwargs["buttons"][0]
        self.assertIn("⬇ 1", button.text)
        self.assertLess(len(button.text), 25)
        self.assertEqual((button.type.data, settings.type.data), (b"get_film:0", b"film:0"))

        await menu.listing("film", 1)
        edit = menu.message.edit.await_args
        self.assertIn(f"{PAGE + 1}. {series.name}", edit.args[0])
        self.assertIn(f"{PAGE + 2}. {episode.name}", edit.args[0])
        self.assertNotIn(films[0].name, edit.args[0])
        show, download, nav, filters = edit.kwargs["buttons"]
        self.assertEqual(filters[-1].type.data, b"filter:series")
        self.assertIn(f"📺 {PAGE + 1}", show[0].text)
        self.assertEqual(show[0].type.data, f"film:{PAGE}".encode())
        self.assertIn(f"⬇ {PAGE + 2}", download[0].text)
        self.assertEqual(download[0].type.data, f"get_film:{PAGE + 1}".encode())
        self.assertEqual(nav[0].type.data, b"film@0")
        self.assertNotIn(b"get_film:0", menu.actions)

    async def test_only_identical_names_show_the_source_and_retry_keeps_number(self):
        hits = [Movie("Остров", "Archive", "one"), Movie("Остров", "Rutube", "two"),
                Movie("Остров", "Мосфильм", "three", "1966")]
        menu = Menu(AsyncMock(), hits)
        await menu.listing("film", retry=1)
        edit = menu.message.edit.await_args
        self.assertIn("1. Остров · Archive", edit.args[0])
        self.assertIn("2. Остров · Rutube", edit.args[0])
        self.assertIn("3. Остров (1966)", edit.args[0])
        self.assertNotIn("Мосфильм", edit.args[0])
        retry = edit.kwargs["buttons"][1][0]
        self.assertIn("2 · Повторить", retry.text)
        self.assertEqual(retry.type.data, b"get_film:1")

    async def test_episode_list_shows_series_year_and_current_season(self):
        series = Movie("Хроники · История одного путешествия", "Кино Mail", "/series_1/", "2024", True,
                       season=1, episode=1)
        menu = Menu(AsyncMock(), [series], counts={1: Season(1), 2: Season(9)}, season=2)
        await menu.listing("episode", 1)
        edit = menu.message.edit.await_args
        self.assertIn(series.title + " (2024)", edit.args[0])
        self.assertIn("Сезон 2", edit.args[0])
        self.assertNotIn("S01E01", edit.args[0])
        self.assertIn(f"Серия {PAGE + 1}", edit.kwargs["buttons"][0][0].text)
        self.assertIn(f"get_episode:{PAGE}".encode(), menu.actions)
        self.assertIn(f"episode:{PAGE}".encode(), menu.actions)
        self.assertIn(b"season@0", menu.actions)
        self.assertIn(b"episode@0", menu.actions)

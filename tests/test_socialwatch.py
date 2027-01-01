import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import aclosing, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile
from aiohttp.test_utils import TestClient, TestServer

from socialwatch import Post, Profile, SourceError, profiles, watch
from socialwatch.api import application
from socialwatch.archive import Archive
from socialwatch.notify import notify, send
from socialwatch.photos import photo_url, photo_worker, save_photos
from socialwatch.sources import check_response, instagram_photos, parse_instagram, parse_x
from socialwatch.xstream import parse_event, stream_x


X = Profile("x", "@Space")
IG = Profile("instagram", "space")


def post(number, profile=X):
    return Post(profile.platform, profile.username, str(number), number, f"Пост {number}",
                f"https://x.com/space/status/{number}", ["https://example.org/image.jpg"])


class SourcesTest(unittest.TestCase):
    def test_handles(self):
        self.assertEqual(profiles(["https://twitter.com/SpAcE/?lang=ru", "@space"],
                                  "https://www.instagram.com/space/"), [X, IG])
        for invalid in ("https://x.com.example.org/space", "../test", "from:a", "x/status/1", ""):
            with self.assertRaises(ValueError):
                Profile("x", invalid)
        with self.assertRaises(ValueError):
            Profile("instagram", "..")

    def test_x_profile(self):
        tweet = {
            "id_str": "1234567890987654321", "user": {"screen_name": "Space"},
            "full_text": "A &amp; B https://t.co/A https://t.co/B",
            "created_at": "Thu Dec 31 15:15:11 +0000 2026",
            "extended_entities": {"media": [
                {"url": "https://t.co/B", "type": "photo", "media_url_https": "https://img/1"},
                {"type": "video", "media_url_https": "https://img/preview"},
                {"type": "photo", "media_url_https": "https://img/2"},
            ]},
            "entities": {"urls": [{"url": "https://t.co/A", "expanded_url": "https://example.org/"}]},
        }
        entries = [{"type": "tweet", "content": {"tweet": t}} for t in
                   (tweet, dict(tweet, retweeted_status={"id": 2}), dict(tweet, user={"screen_name": "else"}))]
        data = {"props": {"pageProps": {"timeline": {"entries": entries}}}}
        page = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
        result, = parse_x(X, page)
        self.assertEqual(result.text, "A & B https://example.org/")
        self.assertEqual(result.id, tweet["id_str"])
        self.assertEqual(result.images, ["https://img/1", "https://img/2"])
        self.assertEqual(result.created_at, 1798730111)

    def test_instagram_embed(self):
        media = {"id": "1111", "shortcode": "ShortCode", "taken_at_timestamp": 200,
                 "display_url": "https://img/1", "edge_media_to_caption": {
                     "edges": [{"node": {"text": 'Тест "JSON" 🚀\nВторая строка'}}]}}
        info = {"context": {"username": "space", "graphql_media": [{"shortcode_media": media}]}}
        page = "<script>init(" + json.dumps({"contextJSON": json.dumps(info)}) + ")</script>"
        result, = parse_instagram(IG, page)
        self.assertEqual(result.text, 'Тест "JSON" 🚀\nВторая строка')
        self.assertEqual(result.url, "https://www.instagram.com/p/ShortCode/")
        self.assertEqual(result.images, ["https://img/1"])
        with self.assertRaises(SourceError):
            parse_instagram(Profile("instagram", "other"), page)

    def test_missing_widget_is_an_error(self):
        for profile, parser in ((X, parse_x), (IG, parse_instagram)):
            with self.assertRaises(SourceError):
                parser(profile, "<html>Please log in</html>")

    def test_instagram_carousel_only_keeps_photos_in_order(self):
        media = {"__typename": "GraphSidecar", "display_url": "cover"}
        self.assertEqual(instagram_photos(media), ([], True))
        media["edge_sidecar_to_children"] = {"edges": [
            {"node": {"display_url": "one"}},
            {"node": {"is_video": True, "display_url": "preview"}},
            {"node": {"display_resources": [{"config_width": 300, "src": "thumbnail"},
                                             {"config_width": 1000, "src": "two"}]}},
        ]}
        self.assertEqual(instagram_photos(media), (["one", "two"], False))
        self.assertEqual(instagram_photos({"__typename": "GraphVideo", "display_url": "cover"}), ([], False))

    def test_only_expected_photo_hosts(self):
        for url in ("http://pbs.twimg.com/media/a", "https://pbs.twimg.com.invalid/a",
                    "https://pbs.twimg.com@localhost/a", "https://127.0.0.1/a", "file:///etc/passwd"):
            with self.assertRaises(SourceError):
                photo_url("x", url)
        signed = "https://scontent-1.cdninstagram.com/a.jpg?token=a%2Fb%2Bc"
        self.assertEqual(str(photo_url("instagram", signed)), signed)

    @patch("socialwatch.sources.time.time", return_value=100)
    def test_rate_limit(self, _):
        response = SimpleNamespace(status=429, headers={"X-Rate-Limit-Reset": "342", "Retry-After": "60"})
        with self.assertRaises(SourceError) as error:
            check_response(response)
        self.assertEqual(error.exception.retry_after, 243)

    def test_stream_filters_author_and_maps_only_attached_media(self):
        event = {"data": {"id": "4", "author_id": "9", "created_at": "2026-12-31T12:00:00Z",
                          "text": "short", "note_tweet": {"text": "full"},
                          "attachments": {"media_keys": ["b", "v", "c"]}},
                 "includes": {"users": [{"id": "9", "username": "Space"}],
                              "media": [{"media_key": "a", "url": "a.jpg"},
                                        {"media_key": "v", "type": "video", "preview_image_url": "frame.jpg"},
                                        {"media_key": "c", "type": "photo", "url": "c.jpg"},
                                        {"media_key": "b", "type": "photo", "url": "b.jpg"}]}}
        self.assertIsNone(parse_event(event, {"other"}))
        parsed = parse_event(event, {"space"})
        self.assertEqual((parsed.text, parsed.images), ("full", ["b.jpg", "c.jpg"]))
        event["data"]["referenced_tweets"] = [{"type": "retweeted"}]
        self.assertIsNone(parse_event(event, {"space"}))


class ArchiveTest(unittest.TestCase):
    def test_first_read_pinned_post_delayed_post_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "feed.sqlite"
            db = Archive(path, chat_id=50)
            self.assertEqual(db.record(X, [post(1), post(9), post(6)]), 0)
            self.assertEqual(db.record(X, [post(5), post(9)]), 0)
            self.assertEqual(db.record(X, [post(12), post(10), post(12)]), 2)
            self.assertEqual(db.record(IG, [post(9, IG)]), 0)
            self.assertEqual(db.record(IG, [post(12, IG)]), 1)
            self.assertEqual(db.record(X, [post(12)], stream=True), 0)
            db.delivered(db.pending()[0].seq)
            db.db.close()

            db = Archive(path, chat_id=50)
            self.addCleanup(db.db.close)
            self.assertEqual(db.record(X, [post(12), post(11), post(10)]), 1)
            self.assertEqual([p.id for p in db.history()], ["10", "12", "12", "11"])
            self.assertEqual([p.seq for p in db.history(after=2)], [3, 4])
            pending, attempts = db.pending()
            self.assertEqual((pending.seq, attempts), (2, 0))
            db.retry(2, 300)
            self.assertEqual(db.pending()[0].seq, 3)
            db.chat_id = 51
            self.assertIsNone(db.pending())

    def test_stream_before_first_snapshot(self):
        db = Archive(":memory:")
        self.addCleanup(db.db.close)
        self.assertEqual(db.record(X, [post(10)], stream=True), 1)
        self.assertEqual(db.record(X, [post(9), post(10)]), 0)
        self.assertEqual(db.record(X, [post(10)]), 0)
        self.assertEqual(db.cursor, 1)


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)


class PhotoSession:
    def __init__(self):
        self.calls = []
        self.broken = set()
        self.page = ""

    @asynccontextmanager
    async def get(self, url, **kwargs):
        link = str(url)
        self.calls.append(link)
        if link.endswith("/embed/"):
            yield SimpleNamespace(status=200, text=AsyncMock(return_value=self.page))
            return
        data = b"<html>login</html>" if link in self.broken else PNG

        async def chunks(size):
            yield data[:10]
            yield data[10:]

        yield SimpleNamespace(status=200, content_length=len(data),
                              content=SimpleNamespace(iter_chunked=chunks))


class PhotosTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.session = PhotoSession()

    async def test_archive_retries_only_missing_after_restart(self):
        path = self.root / "test.db"
        archive = Archive(path, 123, media_dir=self.root)
        photos = ["https://pbs.twimg.com/media/one.jpg", "https://pbs.twimg.com/media/two.jpg"]
        item = replace(post(7), images=photos)
        archive.record(X, [replace(item, id="6", created_at=6)])
        self.assertIsNone(archive.next_photos())
        self.assertEqual(archive.record(X, [item], stream=True), 1)
        self.assertEqual(archive.record(X, [item]), 0)
        self.assertEqual(archive.history(), [])
        self.assertIsNone(archive.pending())
        self.session.broken.add("https://pbs.twimg.com/media/one?format=jpg&name=orig")
        queued, _ = archive.next_photos()
        with self.assertLogs("socialwatch.photos", "WARNING"):
            partial, _ = await save_photos(self.session, queued, self.root)
        self.assertTrue(partial.photos_pending)
        self.assertEqual([Path(p).name for p in partial.image_paths], ["02.png"])
        self.assertEqual(list(self.root.rglob("*.part")), [])
        archive.finish_photos(partial, delay=0)
        self.assertEqual(archive.history()[0], partial)
        self.assertEqual(archive.pending()[0], partial)
        archive.delivered(partial.seq)
        archive.db.close()

        archive = Archive(path, 123, media_dir=self.root)
        self.addCleanup(archive.db.close)
        self.session.broken.clear()
        self.session.calls.clear()
        task = asyncio.create_task(photo_worker(self.session, archive))
        try:
            self.assertTrue(await archive.wait_for_change(2))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.session.calls, ["https://pbs.twimg.com/media/one?format=jpg&name=orig"])
        completed, = archive.history()
        self.assertFalse(completed.photos_pending)
        self.assertIsNone(archive.next_photos())
        self.assertIsNone(archive.pending())
        self.assertEqual(completed.seq, partial.seq)
        self.assertEqual([Path(f).name for f in completed.image_paths], ["01.png", "02.png"])
        for file in completed.image_paths:
            self.assertEqual(Path(file).read_bytes(), PNG)
            self.assertEqual(Path(file).parent, self.root / "x/space/7")
        bot = AsyncMock()
        await send(bot, 123, completed)
        self.assertIsInstance(bot.send_photo.await_args.kwargs["photo"], FSInputFile)

    async def test_missing_carousel_resolved_from_individual_embed(self):
        item = replace(post(9, IG), images=[], photos_pending=True,
                       url="https://www.instagram.com/p/EXample/")
        images = ["https://a.cdninstagram.com/p.jpg?signature=1%2B2", "https://b.fbcdn.net/o.jpg"]
        media = {"id": "9", "shortcode": "EXample", "__typename": "GraphSidecar",
                 "edge_sidecar_to_children": {"edges": [
                     {"node": {"display_url": images[0]}},
                     {"node": {"is_video": True, "display_url": "https://b.fbcdn.net/video.jpg"}},
                     {"node": {"display_url": images[1]}},
                 ]}}
        self.session.page = json.dumps({"contextJSON": json.dumps({"gql_data": {"shortcode_media": media}})})
        saved, _ = await save_photos(self.session, item, self.root)
        self.assertFalse(saved.photos_pending)
        self.assertEqual(saved.images, images)
        self.assertEqual(self.session.calls, [item.url + "embed/", *images])
        self.assertEqual([Path(p).name for p in saved.image_paths], ["01.png", "02.png"])
        self.assertTrue(all(Path(p).is_file() for p in saved.image_paths))

    async def test_poll_and_stream_do_not_save_old_or_duplicate_photos(self):
        item = replace(post(11), images=["https://pbs.twimg.com/media/img.png"])
        snapshots = iter([[post(10)], [item, item, post(10)]])

        async def fetch(session, profile):
            return next(snapshots)

        with patch("socialwatch.fetch", fetch), patch("aiohttp.ClientSession") as factory:
            factory.return_value.__aenter__.return_value = self.session
            async with aclosing(watch(x="space", db=self.root / "test.db", interval=1)) as events:
                received = await asyncio.wait_for(anext(events), 4)
        self.assertEqual(received.image_paths, [str(self.root / "test_media/x/space/11/01.png")])
        self.assertEqual(len(self.session.calls), 1)


class IntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_storage_failure_wakes_consumer(self):
        with patch("socialwatch.fetch", AsyncMock(return_value=[post(1)])), \
             patch.object(Archive, "record", side_effect=sqlite3.OperationalError("disk full")):
            stream = watch(x="space", db=":memory:")
            with self.assertRaisesRegex(sqlite3.OperationalError, "disk full"):
                await asyncio.wait_for(anext(stream), 2)

    async def test_watch_without_api_keys_keeps_other_accounts_running(self):
        snapshots = iter([[post(6, IG)], [post(8, IG), post(6, IG), post(7, IG)]])

        async def fetch(session, profile):
            if profile == X:
                raise SourceError("HTTP 429", 900)
            return next(snapshots)

        with patch("socialwatch.fetch", fetch), self.assertLogs("socialwatch", "WARNING"):
            async with aclosing(watch(x="space", instagram="@Space", db=":memory:", interval=1)) as events:
                first = await asyncio.wait_for(anext(events), 4)
                second = await asyncio.wait_for(anext(events), 1)
                self.assertEqual([first.id, second.id], ["7", "8"])

    async def test_http_history_and_live_event_resume(self):
        archive = Archive(":memory:")
        self.addCleanup(archive.db.close)
        archive.record(X, [post(2)])
        archive.record(X, [post(3)])
        client = TestClient(TestServer(application(archive)))
        self.addAsyncCleanup(client.close)
        try:
            await client.start_server()
        except PermissionError:
            self.skipTest("Тесту HTTP требуется доступ к локальному порту.")
        async with client:
            r = await client.get("/posts?after=0")
            self.assertEqual([p["id"] for p in await r.json()], ["3"])
            self.assertEqual((await client.get("/posts?after=-1")).status, 400)
            stream = await client.get("/events")
            archive.record(X, [post(4)])
            event = await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 2)
            self.assertTrue(event.startswith(b"id: 2\n"))
            self.assertEqual(json.loads(event.split(b"data: ", 1)[1])["text"], "Пост 4")
            stream.close()
            resumed = await client.get("/events?after=0", headers={"Last-Event-ID": "1"})
            self.assertEqual(await asyncio.wait_for(resumed.content.readuntil(b"\n\n"), 2), event)
            resumed.close()

    async def test_telegram_personal_only_fallback_and_unicode(self):
        bot = AsyncMock()
        bot.send_photo.side_effect = TelegramBadRequest(method=None, message="bad image")
        await send(bot, 123, post(1))
        bot.send_photo.assert_awaited_once()
        self.assertIn("Пост 1", bot.send_message.await_args.args[1])
        with self.assertRaises(ValueError):
            await send(bot, -100123, post(1))
        await send(bot, 123, replace(post(2), text="🚀" * 3000))
        message = bot.send_message.await_args.args[1]
        self.assertLessEqual(len(message.encode("utf-16-le")), 8192)
        self.assertTrue(message.endswith(post(2).url))

    async def test_unsent_notification_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "saved.db"
            archive = Archive(path, 123)
            archive.record(X, [post(1)])
            archive.record(X, [post(2)])
            archive.db.close()
            archive = Archive(path, 123)
            bot = AsyncMock()
            attempted = asyncio.Event()
            bot.send_photo.side_effect = lambda *args, **kw: attempted.set()
            task = asyncio.create_task(notify(bot, archive))
            try:
                await asyncio.wait_for(attempted.wait(), timeout=2)
                self.assertIsNone(archive.pending())
                self.assertEqual(bot.send_photo.await_args.args, (123,))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                archive.db.close()

    async def test_stream_adds_and_removes_only_its_own_rules(self):
        session = AsyncMock()
        rules = [{"data": [{"id": "34", "value": "from:other -is:retweet"}]},
                 {"data": [{"id": "35", "value": "from:space -is:retweet"}]}, {}]
        calls = []

        def request(method, url, **kwargs):
            calls.append(kwargs["json"])
            response = AsyncMock()
            response.status = 200
            response.json.return_value = rules.pop(0)
            ctx = AsyncMock()
            ctx.__aenter__.return_value = response
            return ctx

        session.request = request
        session.get = Mock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await stream_x(session, {"space", "other"}, "test-token", None)
        self.assertEqual(calls, [None, {"add": [{"value": "from:space -is:retweet", "tag": "socialwatch"}]},
                                 {"delete": {"ids": ["35"]}}])

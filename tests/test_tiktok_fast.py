import gzip
import io
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request

import tiktok_fast as tt


ID = "1234567890123456789"
PAGE = f"https://www.tiktok.com/@example/video/{ID}"
FIRST = "https://v16-webapp-prime.us.tiktok.com/video/a?signature=a%2Bb"
SECOND = "https://v19.tiktokcdn.com/video/b"
MARKED = "https://v19.tiktokcdn.com/video/marked"


def html(video, video_id=ID):
    item = {"id": video_id, "video": video}
    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": item}}}}
    return b'<script type="application/json" id="__UNIVERSAL_DATA_FOR_REHYDRATION__">' + json.dumps(data).encode() + b"</script>"


def box(key, data):
    return (8 + len(data)).to_bytes(4, "big") + key + data


def movie(payload=b"video"):
    return box(b"ftyp", b"isom") + box(b"moov", b"metadata") + box(b"mdat", payload)


class Response(io.BytesIO):
    def __init__(self, data, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.reason = "Found" if status == 302 else "OK"
        self.url = PAGE
        self.headers = Message()
        self.headers["Content-Length"] = str(len(data))
        for name, value in headers.items():
            self.headers[name] = value

    def info(self):
        return self.headers


class TikTokTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.addCleanup(tt._recent.clear)
        ffmpeg = patch("tiktok_fast._ffmpeg", return_value="ffmpeg")
        ffmpeg.start()
        self.addCleanup(ffmpeg.stop)

    def test_share_and_redirects(self):
        self.assertEqual(tt._page(f"Смотри {PAGE}?sender_id=123 🔥"), (PAGE, ID))
        for link in ["https://vm.tiktok.com/Zx/", "https://vt.tiktok.com/Zx", "https://www.tiktok.com/t/AbC/"]:
            self.assertEqual(tt._page(link), (link, None))
            redirect = tt._Redirect().redirect_request(Request(link), None, 302, "", {}, PAGE + "?lang=en")
            self.assertEqual(redirect.full_url, PAGE)
        for bad in ["https://tiktok.com.example.net/t/123", "https://example.net@vm.tiktok.com/abc",
                    "https://www.tiktok.com/@alice", "https://127.0.0.1/", "https://tiktok.com:88/t/test"]:
            with self.assertRaises(tt.DownloadError):
                tt._page(bad)
        for source in [FIRST, PAGE]:
            with self.assertRaises(tt.DownloadError):
                tt._Redirect().redirect_request(Request(source), None, 302, "", {}, "https://127.0.0.1/")

    def test_stream_selection(self):
        streams = [
            {"PlayAddr": {"UrlList": [FIRST], "DataSize": "1000", "Width": 720, "Height": 1280}},
            {"PlayAddr": {"UrlList": [SECOND], "DataSize": "700", "Width": 576, "Height": 1024}},
            {"PlayAddr": {"UrlList": [MARKED], "DataSize": 200}},
            {"PlayAddr": {"UrlList": [SECOND + "?wm=1", "https://example.net/bad"], "DataSize": 50}},
        ]
        video = tt._video(html({"bitrateInfo": streams, "playAddr": FIRST, "downloadAddr": MARKED}), ID)
        self.assertEqual(list(tt._sources(video, False)), [(SECOND, 700), (FIRST, 1000)])
        self.assertEqual(next(tt._sources(video, True)), (FIRST, 1000))
        self.assertFalse(list(tt._sources({"downloadAddr": MARKED}, False)))
        self.assertFalse(list(tt._sources({"playAddr": FIRST, "hasWatermark": True}, False)))
        with self.assertRaises(tt.DownloadError):
            tt._video(html(video, "9876543210987654321"), ID)

    @patch("tiktok_fast._check_logo")
    @patch("tiktok_fast.build_opener")
    def test_bad_cdn_then_success_and_reuse(self, opener, check):
        video = {"playAddr": [{"src": FIRST}, {"src": SECOND}], "downloadAddr": MARKED}
        client = opener.return_value
        client.open.side_effect = [Response(gzip.compress(html(video)), **{"Content-Encoding": "gzip"}),
                                   Response(b"B" * 20), Response(movie())]
        path = tt.download("https://vt.tiktok.com/Zx/", self.folder)
        self.assertEqual(path.read_bytes(), movie())
        self.assertEqual([c.args[0].full_url for c in client.open.call_args_list],
                         ["https://vt.tiktok.com/Zx/", FIRST, SECOND])
        self.assertEqual(tt.download(PAGE, self.folder), path)
        self.assertEqual(client.open.call_count, 3)
        self.assertTrue(check.called)
        self.assertEqual(list(self.folder.iterdir()), [path])

    @patch.dict(os.environ, {}, clear=True)
    @patch("tiktok_fast._check_logo")
    @patch.object(tt._KeepAlive, "pool")
    def test_pool_shares_connections_but_not_cookies(self, pool, check):
        short = "https://vt.tiktok.com/Zx/"
        page = html({"playAddr": FIRST})
        pool.request.side_effect = [
            Response(b"", 302, Location=PAGE + "?sender_id=12"),
            Response(page, **{"Set-Cookie": "sid=one; Domain=.tiktok.com; Path=/; Secure"}),
            Response(movie()), Response(page), Response(movie()),
        ]
        path = tt.download(short, self.folder)
        self.assertEqual(tt.download(short + "?foo=bar", self.folder), path)
        check.assert_called_once()
        tt.download(PAGE, self.folder / "another")
        calls = pool.request.call_args_list
        self.assertEqual([call.args[1] for call in calls], [short, PAGE, FIRST, PAGE, FIRST])
        self.assertTrue(all(not call.kwargs["redirect"] for call in calls))
        self.assertEqual(calls[2].kwargs["headers"]["Cookie"], "sid=one")
        for call in calls[3:]:
            self.assertNotIn("Cookie", call.kwargs["headers"])

    @patch.object(tt.HTTPSHandler, "https_open")
    @patch.object(tt._KeepAlive, "pool")
    def test_proxy_and_standalone_fallback(self, pool, standard):
        handler = tt._KeepAlive()
        proxied = Request(PAGE)
        proxied.set_proxy("proxy.example:8080", "http")
        handler.https_open(proxied)
        standard.assert_called_once_with(proxied)
        with patch.object(handler, "pool", None):
            direct = Request(PAGE)
            handler.https_open(direct)
            standard.assert_called_with(direct)
        pool.request.assert_not_called()

    @patch("tiktok_fast._check_logo")
    @patch("tiktok_fast.build_opener")
    def test_recent_file_must_be_unchanged(self, opener, check):
        payload = html({"playAddr": FIRST})
        opener.return_value.open.side_effect = [Response(payload), Response(movie()),
                                                Response(payload), Response(movie(b"new"))]
        path = tt.download(PAGE, self.folder)
        self.assertEqual(tt.download(PAGE + "?lang=ru", self.folder), path)
        check.assert_called_once()
        path.unlink()
        self.assertEqual(tt.download(PAGE, self.folder).read_bytes(), movie(b"new"))
        self.assertEqual(check.call_count, 2)
        path.write_bytes(b"damaged")
        with self.assertRaises(tt.DownloadError):
            tt.download(PAGE, self.folder)
        self.assertEqual(path.read_bytes(), b"damaged")

    @patch("tiktok_fast._check_logo")
    @patch("tiktok_fast.build_opener")
    def test_cache_separates_quality_and_expires(self, opener, check):
        payload = html({"playAddr": FIRST})
        opener.return_value.open.side_effect = [Response(payload), Response(movie()),
                                                Response(payload), Response(movie(b"hq"))]
        with patch("tiktok_fast.perf_counter", return_value=1):
            regular = tt.download(PAGE, self.folder)
            best = tt.download(PAGE, self.folder, best=True)
        self.assertNotEqual(regular, best)
        self.assertEqual(best.read_bytes(), movie(b"hq"))
        with patch("tiktok_fast.perf_counter", return_value=602):
            self.assertEqual(tt.download(PAGE, self.folder), regular)
        self.assertEqual(check.call_count, 3)

    @patch("tiktok_fast.build_opener")
    def test_failure_leaves_no_partial_file(self, opener):
        video = {"playAddr": FIRST, "size": str(len(movie()))}
        for reply in (b"<html>oops</html>", movie()[:-1], movie()):
            opener.return_value.open.side_effect = [Response(html(video)), Response(reply)]
            with patch("tiktok_fast._check_logo", side_effect=tt.DownloadError("Логотип")):
                with self.assertRaises(tt.DownloadError):
                    tt.download(PAGE, self.folder)
            self.assertEqual(list(self.folder.iterdir()), [])

    @patch("tiktok_fast.build_opener")
    def test_no_overwrite(self, opener):
        target = self.folder / f"{ID}.mp4"
        target.write_bytes(b"existing")
        with self.assertRaises(tt.DownloadError):
            tt.download(PAGE, self.folder)
        self.assertEqual(target.read_bytes(), b"existing")
        opener.assert_not_called()

    def test_logo_pattern(self):
        frame = bytearray(288 * 512 * 3)
        self.assertFalse(tt._has_logo(frame))
        for y in range(100, 107):
            for x in ([20, 12] if y >= 104 else [20]):
                i = (y * 288 + x) * 3
                frame[i:i+3] = bytes([50, 180, 185])
                frame[i+6:i+9] = b"\xff" * 3
                frame[i+12:i+15] = bytes([200, 70, 80])
        self.assertTrue(tt._has_logo(frame))

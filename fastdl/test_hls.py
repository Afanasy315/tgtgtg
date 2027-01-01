"""Проверки загрузчика на разных данных в каждом фрагменте, без внешних запросов."""

import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from yt_dlp.downloader.hls import HlsFD
from yt_dlp.utils import DownloadError

from fastdl import FastDL
from fastdl.__main__ import main
from fastdl.media import downloader
from fastdl.routing import Route


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.target = self.folder / 'out.ts'
        self.events = []
        self.seen = []
        self.get = self.enterContext(patch('fastdl.hls.requests.Session.get'))

    def transfer(self, handler, count=6, *, init=False, hook=None):
        def get(url, content_callback, **kwargs):
            number = int(url.rsplit('/', 1)[1])
            self.seen.append(number)
            status = handler(number, content_callback)
            return SimpleNamespace(status_code=status or 200)
        self.get.side_effect = get
        data = '#EXTM3U\n#EXT-X-TARGETDURATION:1\n'
        if init:
            data += '#EXT-X-MAP:URI="0"\n'
        data += ''.join(f'#EXTINF:1,\n{i}\n' for i in range(1, count + 1)) + '#EXT-X-ENDLIST\n'
        info = {'url': 'https://example.invalid/sample.m3u8', 'protocol': 'm3u8_native',
                'hls_media_playlist_data': data, 'title': 'Test', 'id': '1', 'ext': 'ts'}
        with downloader(Route(), 3, self.folder, progress_hook=hook or self.events.append) as dl:
            dl.dl(str(self.target), info)

    def test_out_of_order_replies_and_public_progress(self):
        released = Event()
        def serve(i, write):
            if i == 1:
                self.assertTrue(released.wait(timeout=3))
            if i == 3:
                released.set()
            write(bytes([i]))
        self.transfer(serve)
        self.assertEqual(self.target.read_bytes(), bytes(range(1, 7)))
        self.assertEqual([s['fragment_index'] for s in self.events[:-1]], list(range(1, 7)))
        self.assertEqual(self.events[-1]['status'], 'finished')
        self.assertEqual(self.events[-1]['total_bytes'], 6)
        self.assertFalse(any('info_dict' in s for s in self.events))

    def test_failed_fragment_resume_after_torn_write(self):
        def fail(i, write):
            write(bytes([i]))
            if i == 3:
                return 403
        with self.assertRaisesRegex(DownloadError, '403'):
            self.transfer(fail, count=30)
        self.assertLessEqual(len(self.seen), 8)
        self.assertFalse(self.target.exists())
        part = self.folder / 'out.ts.part'
        self.assertEqual(part.read_bytes(), b'\x01\x02')
        state = json.loads((self.folder / 'out.ts.ytdl').read_text())['downloader']
        self.assertEqual(state['current_fragment']['index'], 2)
        with part.open('ab') as file:
            file.write(b'uncommitted bytes')
        self.seen.clear()
        def succeed(i, write):
            write(bytes([i]))
        self.transfer(succeed, count=30)
        self.assertEqual(self.target.read_bytes(), bytes(range(1, 31)))
        self.assertCountEqual(self.seen, range(3, 31))
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_retry_discards_partial_body_and_spills_large_fragment(self):
        def serve(i, write):
            if i == 2 and self.seen.count(i) == 1:
                write(b'error page')
                return 503
            write(b'x' * (3 * 1024**2) if i == 1 else b'y')
        with patch('fastdl.hls.sleep'):
            self.transfer(serve, count=2)
        self.assertEqual(self.seen.count(2), 2)
        self.assertEqual(self.target.read_bytes(), b'x' * (3 * 1024**2) + b'y')

    def test_interrupted_init_segment_is_not_written_twice(self):
        def serve(i, write):
            write(bytes([i]))
        def stop(event):
            if event.get('fragment_index') == 2:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.transfer(serve, init=True, hook=stop)
        self.seen.clear()
        self.transfer(serve, init=True)
        self.assertNotIn(0, self.seen)
        self.assertEqual(self.target.read_bytes(), bytes(range(7)))

    def test_byte_range_uses_native_path(self):
        info = {'url': 'https://example.invalid/file.m3u8', 'protocol': 'm3u8_native', 'id': 'test', 'ext': 'ts',
                'hls_media_playlist_data': '#EXTM3U\n#EXTINF:1,\n#EXT-X-BYTERANGE:4@0\n1\n#EXT-X-ENDLIST\n'}
        def fallback(fd, ctx, *args):
            ctx['dest_stream'].close()
            return True
        with downloader(Route(), 3, self.folder) as dl, \
                patch.object(HlsFD, 'download_and_append_fragments', autospec=True, side_effect=fallback) as native:
            dl.dl(str(self.target), info)
        native.assert_called_once()
        self.get.assert_not_called()

    def test_ctrl_c_skips_rest_of_queue(self):
        args = ['fastdl', 'get', 'https://rutube.ru/video/abc', 'https://rutube.ru/video/def']
        with patch('sys.argv', args), patch('fastdl.__main__.project_config', return_value=None), \
                patch.object(FastDL, 'download', side_effect=KeyboardInterrupt) as save, \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(), 130)
        self.assertIn('Остановлено', err.getvalue())
        save.assert_called_once()

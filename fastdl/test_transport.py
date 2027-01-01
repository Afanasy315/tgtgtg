"""Проверки на loopback. Сервер сам возвращает данные и ничего не пересылает."""

import os
import unittest
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from fastdl.client import quick_info
from fastdl.media import downloader
from fastdl.routing import Route

RESPONSES = {
    '/title': b'<title>Example</title>',
    '/test.m3u8': b'#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXT-X-ENDLIST\n',
    '/a.ts': b'first',
    '/b.ts': b'second',
}


class Fixture(StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        if self.server.mode == 'socks5h':
            # SOCKS5 без авторизации. Имя должно прийти на сервер без локального DNS.
            if self.rfile.read(1) != b'\x05':
                return
            self.rfile.read(self.rfile.read(1)[0])
            self.wfile.write(b'\x05\x00')
            if self.rfile.read(4) != b'\x05\x01\x00\x03':
                return
            if self.rfile.read(self.rfile.read(1)[0]) != b'media.invalid':
                return
            self.rfile.read(2)
            self.wfile.write(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50')
        line = self.rfile.readline().decode().split()
        if not line:
            return
        url = urlsplit(line[1])
        if self.server.mode == 'http' and url.hostname != 'media.invalid':
            return
        while self.rfile.readline() not in (b'\r\n', b''):
            pass
        self.server.seen.append(url.path)
        data = RESPONSES[url.path]
        self.wfile.write(f'HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n'.encode() + data)


class TransportTests(unittest.TestCase):
    def test_metadata_playlist_and_fragments(self):
        for mode in ('system', 'http', 'socks5h'):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                try:
                    server = ThreadingTCPServer(('127.0.0.1', 0), Fixture)
                except PermissionError:
                    self.skipTest('Нет доступа к loopback')
                server.mode, server.seen = mode, []
                with server, patch.dict(os.environ, NO_PROXY='*', no_proxy='*', FASTDL_CACHE=tmp):
                    Thread(target=server.serve_forever, daemon=True).start()
                    try:
                        address = f'127.0.0.1:{server.server_address[1]}'
                        route = Route() if mode == 'system' else Route.parse(f'{mode}://{address}', 'default')
                        origin = 'http://' + (address if mode == 'system' else 'media.invalid')
                        self.assertEqual(quick_info('VK', origin + '/title', route), 'Example')
                        target = Path(tmp) / 'result.ts'
                        with downloader(route, 2, tmp) as dl:
                            dl.dl(str(target), {'id': 'test', 'title': 'data', 'url': origin + '/test.m3u8',
                                               'protocol': 'm3u8_native', 'ext': 'ts'})
                        self.assertEqual(target.read_bytes(), b'firstsecond')
                        self.assertCountEqual(server.seen, RESPONSES)
                    finally:
                        server.shutdown()

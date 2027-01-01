"""Сравнение передачи HLS и записи на диск через 127.0.0.1 без запросов к медиасервисам."""

import argparse
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, sleep

from yt_dlp import YoutubeDL

from fastdl.media import downloader
from fastdl.routing import Route

ROOT = Path(__file__).resolve().parent


def make_segment(hd=False):
    ffmpeg = shutil.which('ffmpeg') or ROOT / '.venv/bin/ffmpeg'
    pattern = '1920x1080:rate=24' if hd else '320x180:rate=15'
    return subprocess.check_output([
        ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=' + pattern,
        '-t', '1', '-an', '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast', '-f', 'mpegts', '-',
    ])


class LocalServer(ThreadingHTTPServer):
    request_queue_size = 64


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True  # TCP_NODELAY, чтобы задержка ACK не искажала короткие ответы.

    def do_GET(self):
        if self.path == '/index.m3u8':
            body, mime = self.server.playlist, 'application/vnd.apple.mpegurl'
        elif self.path in self.server.segments:
            self.server.seen.add(self.path)
            sleep(self.server.delay)
            body, mime = self.server.segment, 'video/mp2t'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def measure(server, name, workers, base):
    target = base / 'result.ts'
    info = {'id': 'test', 'title': 'test', 'protocol': 'm3u8_native', 'ext': 'ts',
            'url': f'http://127.0.0.1:{server.server_port}/index.m3u8'}
    client = downloader(Route(), workers, base) if name == 'FastDL' else YoutubeDL({
        'quiet': True, 'noprogress': True, 'proxy': '', 'external_downloader': 'native',
        'concurrent_fragment_downloads': workers, 'skip_unavailable_fragments': False,
        'socket_timeout': 15, 'retries': 2, 'fragment_retries': 2,
    }, auto_init=False)
    server.seen = set()
    with client:
        start = perf_counter()
        ok, _ = client.dl(str(target), info)
        elapsed = perf_counter() - start
    if not ok or server.seen != server.segments:
        raise RuntimeError(f'{name} -N {workers} получил не все фрагменты')
    with target.open('rb') as saved:
        for _ in server.segments:
            if saved.read(len(server.segment)) != server.segment:
                raise RuntimeError(f'{name} -N {workers} вернул отличающиеся данные')
        if saved.read(1):
            raise RuntimeError(f'{name} -N {workers} записал лишние байты')
    return elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--segments', type=int, default=96, help='число секундных фрагментов (96)')
    parser.add_argument('--delay-ms', type=int, default=80, help='задержка на фрагмент в мс (80)')
    parser.add_argument('--rounds', type=int, default=4, help='число прогонов на режим (4)')
    parser.add_argument('--hd', action='store_true', help='крупные фрагменты 1920×1080 без звука')
    parser.add_argument('-N', '--workers', type=int, default=12, help='потоки для сравнения с равным N (12)')
    args = parser.parse_args()
    if args.segments < 1 or args.rounds < 1 or not 0 <= args.delay_ms <= 10000 or not 1 <= args.workers <= 16:
        parser.error('Число фрагментов и прогонов должно быть положительным, задержка 0–10000 мс, потоки 1–16')
    runs = {('yt-dlp', n): [] for n in (1, 4, args.workers)}
    runs['FastDL', args.workers] = []
    order = list(runs)
    segment = make_segment(args.hd)
    paths = [f'/part{i}.ts' for i in range(args.segments)]
    playlist = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n'
    playlist += ''.join(f'#EXTINF:1,\n{path}\n' for path in paths) + '#EXT-X-ENDLIST\n'
    print(f'HLS на 127.0.0.1 · {args.segments} фрагментов · {args.delay_ms} мс на каждый · '
          f'{len(segment) * args.segments} байт на запуск', flush=True)
    with LocalServer(('127.0.0.1', 0), Handler) as server:
        server.segment, server.segments = segment, set(paths)
        server.playlist, server.delay = playlist.encode(), args.delay_ms / 1000
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for i in range(args.rounds):
                for name, workers in order:
                    with TemporaryDirectory(dir=ROOT) as tmp:
                        elapsed = measure(server, name, workers, Path(tmp))
                    runs[name, workers].append(elapsed)
                    print(f'{i + 1}/{args.rounds} · {name} -N {workers} · {elapsed:.3f} с · байты совпали', flush=True)
                # За четыре раунда каждый режим один раз идёт первым, вторым, третьим и четвёртым.
                order = order[1:] + order[:1]
        finally:
            server.shutdown()
    fast = median(runs['FastDL', args.workers])
    for (name, workers), times in runs.items():
        print(f'{name} -N {workers} · медиана {median(times):.3f} с · время относительно FastDL {median(times) / fast:.2f}×')


if __name__ == '__main__':
    main()

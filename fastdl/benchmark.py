"""Контрольный прогон HLS на localhost, без обращения к медиасервисам."""

import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, sleep

from fastdl.media import downloader
from fastdl.routing import Route

ROOT = Path(__file__).resolve().parent


class DelayedFiles(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.endswith('.ts'):
            sleep(0.080)
        super().do_GET()

    def log_message(self, *args):
        pass


def measure(base, url, workers, expected):
    target = base / 'result.ts'
    with downloader(Route(), workers, base) as dl:
        start = perf_counter()
        ok, _ = dl.dl(str(target), {
            'id': 'local', 'title': 'local', 'url': url, 'protocol': 'm3u8_native', 'ext': 'ts',
        })
        elapsed = perf_counter() - start
    if not ok or target.read_bytes() != expected:
        raise RuntimeError('Содержимое файла отличается от исходных фрагментов')
    target.unlink()
    return elapsed


def benchmark(base):
    source = base / 'input'
    source.mkdir()
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=15',
        '-t', '12', '-an', '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '15', '-sc_threshold', '0',
        '-f', 'hls', '-hls_time', '1', '-hls_list_size', '0', '-hls_segment_filename', 'part%02d.ts',
        'index.m3u8',
    ], cwd=source, check=True)
    parts = sorted(source.glob('part*.ts'))
    expected = b''.join(p.read_bytes() for p in parts)
    timings = {1: [], 4: []}
    handler = partial(DelayedFiles, directory=str(source))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        url = f'http://127.0.0.1:{server.server_port}/index.m3u8'
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for n in (1, 4, 4, 1, 1, 4):
                timings[n].append(measure(base, url, n, expected))
        finally:
            server.shutdown()
    print(f'HLS · {len(parts)} фрагментов · задержка 80 мс на фрагмент · {len(expected)} байт совпали во всех прогонах')
    for workers, times in timings.items():
        print(f'-N {workers} · медиана {median(times):.3f} с · прогоны', *(f'{t:.3f}' for t in times))
    print(f'Ускорение на тестовом HLS {median(timings[1]) / median(timings[4]):.2f}×')


if __name__ == '__main__':
    with TemporaryDirectory(dir=ROOT) as folder:
        benchmark(Path(folder))

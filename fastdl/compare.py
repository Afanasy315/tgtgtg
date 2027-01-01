"""Парное сравнение CLI на полном файле, без кэша готовых записей."""

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from fastdl.client import safe_error, service, valid_format_id
from fastdl.routing import SERVICES, load_routes, select

ROOT = Path(__file__).resolve().parent

# Стандартный CLI yt-dlp на requests. Linux привязывает сокеты обеих сетей
# к тому же интерфейсу, что использует FastDL. Маршруты системы не меняются.
STOCK = """
import os, socket, sys
dev = sys.argv.pop(1)
sys.argv[1:1] = ['--proxy', os.environ.pop('FASTDL_BENCH_PROXY')]
def bind(event, args):
    if event == 'socket.connect' and args[0].family in (socket.AF_INET, socket.AF_INET6):
        args[0].setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, dev.encode() + b'\\0')
if dev:
    sys.addaudithook(bind)
import yt_dlp
yt_dlp.main()
"""


def trial(name, url, format_id, route, folder, cache, timeout):
    folder.mkdir()
    env = dict(os.environ, PATH=f'{ROOT}/.venv/bin:{os.environ["PATH"]}', FASTDL_CACHE=str(cache))
    if name == 'yt-dlp':
        env['FASTDL_BENCH_PROXY'] = route.proxy or ''
        cmd = [sys.executable, '-c', STOCK, route.device or '', '--ignore-config', '--no-playlist',
               '--js-runtimes', 'node', '--no-progress', '--cache-dir', str(cache),
               '--no-check-formats', '--abort-on-unavailable-fragments', '--socket-timeout', '15',
               '--retries', '2', '--fragment-retries', '2', '--extractor-retries', '1',
               '--match-filter', '!is_live', '--downloader', 'native',
               '--downloader-args', 'ffmpeg_i:-protocol_whitelist file,pipe',
               '-o', str(folder / 'result.%(ext)s'), '-f', format_id, '--', url]
    else:
        env.pop('FASTDL_CONFIG', None)
        env['FASTDL_' + SERVICES[service(url)].upper()] = route.proxy or route.label
        cmd = [sys.executable, '-m', 'fastdl', 'get', '-o', str(folder), '-f', format_id, url]
    start = perf_counter()
    try:
        proc = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError(f'таймаут {timeout} с') from None
    elapsed = perf_counter() - start
    files = list(folder.iterdir())
    if proc.returncode or len(files) != 1 or not files[0].is_file() or files[0].suffix in ('.part', '.ytdl'):
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        reason = safe_error(lines[-1]) if lines else 'нет одного готового файла'
        raise ValueError(f'{elapsed:.2f} с · {reason[:220]}')
    path = files[0]
    # Декодирование и проверка содержимого не входят в измеряемый интервал.
    decoded = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-i', str(path), '-f', 'null', '-'],
                             env=env, stderr=subprocess.PIPE)
    if decoded.returncode or not path.stat().st_size:
        raise ValueError('файл пуст или не декодируется')
    with path.open('rb') as source:
        return elapsed, path.stat().st_size, hashlib.file_digest(source, 'sha256').hexdigest()


def compare(url, format_id, rounds, timeout, base, config=None):
    site = service(url)
    if site not in ('SoundCloud', 'RuTube', 'VK Видео', 'YouTube'):
        raise ValueError('Для сравнения нужна ссылка на отдельную запись с поддержкой get')
    local = ROOT / 'routes.local.toml'
    if config is None and 'FASTDL_CONFIG' not in os.environ and local.is_file():
        config = local
    route = select(load_routes(config=config), site)
    print(f'{site} · {route.label} · {format_id} · {rounds} пар', flush=True)
    names = ['yt-dlp', 'FastDL']
    times = {name: [] for name in names}
    for i in range(rounds):
        results = {}
        for name in (names if i % 2 == 0 else names[::-1]):
            try:
                result = trial(name, url, format_id, route, base / f'{i}-{name}', base / name, timeout)
                results[name] = result
                print(f'{i + 1} · {name} · {result[0]:.3f} с · {result[1]} байт · {result[2][:16]}', flush=True)
            except ValueError as error:
                print(f'{i + 1} · {name} · ошибка · {error}', flush=True)
        if len(results) < 2 or results[names[0]][1:] != results[names[1]][1:]:
            print('Пара исключена. Нужны два побайтно одинаковых файла.', flush=True)
            continue
        for name in names:
            times[name].append(results[name][0])
    count = len(times[names[0]])
    if count:
        stock, fast = (median(times[name]) for name in names)
        wins = sum(fast_time < stock_time for stock_time, fast_time in zip(*times.values()))
        print(f'Проверено {count}/{rounds} · медианы yt-dlp {stock:.3f} с · FastDL {fast:.3f} с · '
              f'изменение времени {(fast / stock - 1):+.1%} · FastDL быстрее в {wins}/{count} парах')
    return count == rounds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    parser.add_argument('--config', type=Path, help='файл TOML с таблицей [routes]')
    parser.add_argument('-f', '--format-id', required=True, help='один ID из formats')
    parser.add_argument('-r', '--rounds', type=int, default=3, choices=range(1, 8))
    parser.add_argument('--timeout', type=int, default=120, help='секунд на один запуск')
    args = parser.parse_args()
    if not valid_format_id(args.format_id) or args.timeout <= 0:
        parser.error('Проверьте ID формата и таймаут')
    with TemporaryDirectory(dir=ROOT) as folder:
        try:
            return int(not compare(args.url, args.format_id, args.rounds, args.timeout, Path(folder), args.config))
        except (ValueError, OSError) as error:
            parser.error(str(error))


if __name__ == '__main__':
    sys.exit(main())

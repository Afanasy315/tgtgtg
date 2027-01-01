"""Проверка сети, метаданные и загрузка открытых записей."""

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from .client import DEFAULT_FRAGMENTS, PAGES, Download, FastDL, Formats, clean, safe_error, service
from .links import track_id
from .progress import TerminalProgress, format_size
from .routing import FastDLError, select


def project_config():
    # Используем профиль проекта, которому принадлежит .venv. Текущая папка
    # может быть чужой и не должна влиять на выбор прокси.
    env = Path(sys.prefix)
    local = env.parent / 'routes.local.toml'
    if env.name == '.venv' and (env.parent / 'fastdl' / '__main__.py').is_file() and local.is_file():
        return local
    return None


def render(result):
    if isinstance(result, Download):
        if result.cached:
            return f'уже есть · {result.path}'
        if result.extract_seconds is not None:
            return (f'разбор {result.extract_seconds:.2f} с · '
                    f'загрузка и обработка {result.download_seconds:.2f} с · {result.path}')
        return str(result.path)
    if isinstance(result, Formats):
        choices = ', '.join(f'{f.id} ({f.description})' for f in result.formats)
        return f'{result.title} · форматов {len(result.formats)} · {choices}'
    return result


def display_result(label, elapsed, result):
    if isinstance(result, Download) and sys.stdout.isatty():
        state = 'Уже на диске' if result.cached else 'Готово'
        print(f'{state} · {label} · {format_size(result.path.stat().st_size)} · {elapsed:.2f} с')
        if result.download_seconds is not None:
            print(f'  Разбор ссылки {result.extract_seconds:.2f} с · загрузка и обработка {result.download_seconds:.2f} с')
        print(f'  {clean(str(result.path))}', flush=True)
    elif isinstance(result, Formats) and sys.stdout.isatty():
        groups = {}
        for item in result.formats:
            groups.setdefault(clean(item.description), []).append(clean(item.id))
        print(f'{clean(result.title)} · {label} · {elapsed:.2f} с')
        for description, ids in groups.items():
            print(f'  {description:>14}  {", ".join(ids)}')
    else:
        print(f'{label} · {elapsed:.2f} с · {clean(render(result))}', flush=True)


def run_one(client, url, args):
    start = perf_counter()
    label = 'Ссылка'
    try:
        label = service(url)
        search = args.short_form and label == 'Spotify' and args.rss is None
        label += f' [{client.route_for(url)}]'
        if args.rss:
            label += f" · RSS [{select(client._routes, 'RSS').label}]"
        if args.command == 'routes':
            print(label)
            return True
        elif args.command == 'links' or search:
            if search:
                print('Spotify не выдаёт аудиофайл. Ищу страницы релиза для прослушивания.', file=sys.stderr)
            links = client.links(url)
            pages = '\n'.join(f'  {name}  {link}' for name, link in links.items())
            print(f'{label} · {track_id(url)} · найдено площадок {len(links)}\n{pages}', flush=True)
            return True
        elif args.command == 'get':
            with TerminalProgress(enabled=not args.no_progress) as hook:
                result = client.download(url, audio=args.audio, format_id=args.format_id, cookies=args.cookies,
                                         rss=args.rss, progress_hook=hook)
        elif args.command == 'formats':
            result = client.formats(url, cookies=args.cookies, rss=args.rss)
        elif args.command == 'check':
            result = client.check(url)
        else:
            result = client.info(url)
    except ValueError as exc:
        print(f'{label} · {perf_counter() - start:.2f} с · ошибка · {safe_error(exc)}', file=sys.stderr, flush=True)
        return False
    display_result(label, perf_counter() - start, result)
    return True


def main():
    parser = argparse.ArgumentParser(
        prog='fastdl', description=__doc__, usage='fastdl [КОМАНДА] [ПАРАМЕТРЫ] [ССЫЛКА ...]',
        formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False,
        epilog='Примеры\n  fastdl URL\n  fastdl routes\n  fastdl formats URL\n  fastdl get -N 4 -o downloads URL')
    parser._positionals.title = 'Команды'
    parser._optionals.title = 'Параметры'
    parser.add_argument('-h', '--help', action='help', help='показать справку')
    parser.add_argument('command', metavar='КОМАНДА или URL',
                        help='по умолчанию get, для трека Spotify — links. '
                        'get — скачать, formats — показать качество, info — узнать название, '
                        'links — найти страницы релиза по ссылке Spotify, '
                        'routes — показать маршруты, check — проверить доступ')
    parser.add_argument('urls', nargs='*', metavar='URL', help='одна или несколько ссылок в кавычках')
    parser.add_argument('--config', type=Path, help='файл TOML с таблицей [routes]')
    parser.add_argument('-N', '--fragments', type=int, metavar='N', default=DEFAULT_FRAGMENTS,
                        help='одновременных фрагментов HLS/DASH (1–16, по умолчанию %(default)s)')
    parser.add_argument('--no-progress', action='store_true', help='скрыть индикатор загрузки')
    parser.add_argument('-o', '--output', type=Path, default=os.getenv('FASTDL_OUTPUT', 'downloads'), help='папка для файлов')
    parser.add_argument('-a', '--audio', action='store_true', help='сохранить только звук с помощью ffmpeg')
    parser.add_argument('-f', '--format-id', help='точный идентификатор из formats, например url720')
    parser.add_argument('--cookies', type=Path, metavar='FILE', help='ваш локальный файл Netscape для formats и get')
    parser.add_argument('--rss', metavar='URL', help='публичная RSS-лента автора для разговорного выпуска')
    args = parser.parse_intermixed_args()
    args.short_form = args.command.lower().startswith(('https://', 'http://', 'spotify:track:'))
    if args.short_form:
        args.urls.insert(0, args.command)
        args.command = 'get'
    elif args.command not in ('routes', 'check', 'info', 'links', 'formats', 'get'):
        parser.error('ожидается ссылка или команда routes, check, info, links, formats, get')
    if args.command not in ('check', 'routes') and not args.urls:
        parser.error('нужна хотя бы одна ссылка')
    if (args.audio or args.format_id is not None) and args.command != 'get':
        parser.error('-a и -f применимы только к get')
    if (args.cookies or args.rss is not None) and args.command not in ('get', 'formats'):
        parser.error('--rss и --cookies применимы только к get и formats')
    if args.config is None and 'FASTDL_CONFIG' not in os.environ:
        args.config = project_config()
    try:
        client = FastDL(config=args.config, output=args.output, fragments=args.fragments)
    except FastDLError as exc:
        parser.error(str(exc))
    urls = list(dict.fromkeys(args.urls or PAGES.values()))
    if args.command in ('get', 'routes'):
        # При Ctrl+C прерываем активную загрузку, не запуская следующие ссылки.
        try:
            results = [run_one(client, url, args) for url in urls]
        except KeyboardInterrupt:
            print('Остановлено. Для продолжения повторите ту же команду.', file=sys.stderr)
            return 130
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda url: run_one(client, url, args), urls))
    if args.command == 'routes' and not args.urls:
        try:
            print(f"RSS [{select(client._routes, 'RSS').label}]")
        except FastDLError as exc:
            print(f'RSS · ошибка · {exc}', file=sys.stderr)
            return 1
    return int(not all(results))


if __name__ == '__main__':
    sys.exit(main())

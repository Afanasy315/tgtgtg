import argparse
import asyncio
import os
from pathlib import Path
from time import monotonic

import aiohttp
from dotenv import load_dotenv

from . import MovieError, download, search, seasons, select_episode, session, variants
from .media import MAX_FILE, MIB, best_quality


def choose(items, number, what):
    if not 1 <= number <= len(items):
        raise MovieError(f"{what} — укажите номер от 1 до {len(items)}.")
    return items[number - 1]


async def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env.moviebot")
    load_dotenv(root / ".env")
    parser = argparse.ArgumentParser(prog="python -m moviebot",
                                     description="Поиск фильмов и сериалов, загрузка MP4 и запуск Telegram-бота")
    parser.add_argument("--interface", default=os.getenv("MOVIE_INTERFACE"),
                        help="интерфейс загрузчика в Linux, например wlo1 или tun2")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bot", help="запустить бота")
    for name in ("search", "info", "get"):
        command = commands.add_parser(name)
        command.add_argument("title", help="название с необязательным годом или номером серии S01E02")
        if name != "search":
            command.add_argument("-n", "--result", type=int, default=1, help="номер фильма в выдаче")
        if name == "get":
            command.add_argument("-q", "--quality", type=int, help="номер варианта из info")
            command.add_argument("-a", "--audio", type=int, default=1, help="номер озвучки")
            command.add_argument("-s", "--subs", type=int, help="номер субтитров")
            command.add_argument("--burn", action="store_true", help="вшить выбранные субтитры в кадр")
            command.add_argument("-N", "--workers", type=int, default=6, help="параллельные фрагменты HLS и MP4 (1–12)")
            command.add_argument("-o", "--output", type=Path, default=Path("downloads/movie.mp4"))
    args = parser.parse_args()
    if args.command == "bot":
        from .bot import run
        await run(args.interface)
        return
    start = monotonic()
    async with session(args.interface) as http:
        hits = await search(http, args.title)
        if not hits:
            raise MovieError("Ничего не найдено. Попробуйте оригинальное название.")
        if args.command == "search":
            for n, movie in enumerate(hits, 1):
                print(f"{n}. {movie.name} · {movie.source}")
            return
        movie = choose(hits, args.result, "Фильм")
        if movie.has_seasons:
            counts = await seasons(http, movie)
            if not movie.episode:
                print(movie.name, movie.page, sep="\n")
                for number, season in counts.items():
                    print(f"Сезон {number} · серий в каталоге — {season.count}")
                if args.command == "info":
                    return
                raise MovieError("Укажите серию в конце названия, например S01E02.")
            movie = select_episode(movie, counts, movie.season, movie.episode)
        videos = await variants(http, movie)
        print(f"{movie.name} · {movie.source} · поиск и разбор {monotonic() - start:.2f} с", flush=True)
        if args.command == "info":
            print(movie.page)
            for i, v in enumerate(videos, 1):
                print(f"{i}. {v.quality} · {'HLS' if v.hls else 'файл'}")
                for name, tracks in (("Озвучка", v.audio), ("Субтитры", v.subs)):
                    if tracks:
                        print("   " + name + " — " + ", ".join(f"{n}. {t.name}" for n, t in enumerate(tracks, 1)))
            return
        if args.output.suffix.lower() != ".mp4":
            raise MovieError("Укажите имя файла с расширением .mp4.")
        video = (choose(videos, args.quality, "Качество") if args.quality is not None
                 else videos[best_quality(videos, videos[0].edition)])
        print(video.quality + (" · " + video.edition if video.edition else ""), flush=True)
        start = monotonic()
        last = start

        async def progress(done, total):
            nonlocal last
            if total and monotonic() - last >= 20:
                last = monotonic()
                print(f"Загружено {done / total:.0%} · {last - start:.0f} с", flush=True)

        # На диске можно сохранить и файл, который не помещается в Telegram.
        path = await download(http, video, args.output, audio=args.audio - 1, burn=args.burn,
                              sub=None if args.subs is None else args.subs - 1, workers=args.workers, progress=progress,
                              limit=max(MAX_FILE, int(video.size * 1.2)))
        print(f"{path.resolve()} · {path.stat().st_size / MIB:.2f} МБ · загрузка и сборка {monotonic() - start:.2f} с")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit("Загрузка остановлена.") from None
    except MovieError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, asyncio.TimeoutError, aiohttp.ClientError, ValueError, KeyError) as exc:
        raise SystemExit(f"Ошибка источника или записи файла ({type(exc).__name__}).") from None

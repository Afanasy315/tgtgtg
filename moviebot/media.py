"""HTTP и HLS VOD. FFmpeg получает только уже скачанные локальные файлы."""

import asyncio
import hashlib
import os
import re
import shutil
import socket
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit

import aiohttp
import imageio_ffmpeg
import m3u8

MIB = 1024 * 1024
MAX_FILE = 2000 * MIB
RANGE_SIZE = MIB
HOSTS = ("archive.org", "mosfilm.ru", "rutube.ru", "rtbcdn.ru", "rutubelist.ru", "tvigle.ru", "kino.mail.ru",
         "download.blender.org", "devstreaming-cdn.apple.com", "storage.googleapis.com")


class MovieError(Exception):
    pass


@dataclass(frozen=True)
class Track:
    name: str
    url: str = ""


@dataclass(frozen=True)
class Video:
    url: str
    height: int
    size: int
    audio: tuple[Track, ...] = (Track("В составе видео"),)
    subs: tuple[Track, ...] = ()
    hls: bool = False
    label: str = ""
    sha1: str = ""
    edition: str = ""
    video_id: str = ""
    parts: tuple["Video", ...] = ()
    provider: str = ""
    width: int = 0
    mirrors: tuple[str, ...] = ()

    @property
    def resolution(self):
        if self.width and self.height:
            return f"{self.width}×{self.height}"
        return f"{self.height}p" if self.height else "Исходный файл"

    @property
    def quality(self):
        name = self.resolution
        if self.label:
            name += f" · {self.label}"
        if self.size:
            name += f" · {'≈' if self.hls else ''}{self.size / MIB:.1f} МиБ"
        return name


def best_quality(videos, edition, *, limit=None):
    indices = [i for i, v in enumerate(videos) if v.edition == edition]
    fits = [i for i in indices if limit is None or videos[i].size <= limit]
    if not fits:
        return min(indices, key=lambda i: videos[i].size)
    return max(fits, key=lambda i: (videos[i].height, videos[i].width))


def session(interface=None):
    def bind(address):
        sock = socket.socket(*address[:3])
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
        except BaseException:
            sock.close()
            raise
        return sock

    if interface:
        try:
            socket.if_nametoindex(interface)
        except (OSError, ValueError) as exc:
            raise MovieError(f"Сетевой интерфейс {interface!r} недоступен.") from exc
    return aiohttp.ClientSession(headers={"User-Agent": "FilmSearch/1.0 (Telegram film catalog)"},
                                 connector=aiohttp.TCPConnector(ttl_dns_cache=60, limit_per_host=12,
                                                               socket_factory=bind if interface else None),
                                 timeout=aiohttp.ClientTimeout(total=None, connect=20, sock_read=30),
                                 trust_env=True, cookie_jar=aiohttp.DummyCookieJar())


def check_url(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.port is not None
            or not any(host == h or host.endswith("." + h) for h in HOSTS)
            or "\\" in url or any(c.isspace() or not c.isprintable() for c in url)):
        raise MovieError("Источник прислал ссылку на неподдерживаемый сервер.")


@asynccontextmanager
async def response(http, url, *, headers=None):
    for _ in range(6):
        check_url(url)
        async with http.get(url, allow_redirects=False, headers=headers) as r:
            if r.status in (301, 302, 303, 307, 308) and "Location" in r.headers:
                url = urljoin(str(r.url), r.headers["Location"])
                continue
            r.raise_for_status()
            if r.status != 200 and not (headers and "Range" in headers and r.status == 206):
                raise MovieError(f"Неожиданный ответ сервера HTTP {r.status}.")
            yield r
            return
    raise MovieError("Слишком много перенаправлений.")


async def read(http, url, limit=8 * MIB, *, attempts=2):
    for attempt in range(attempts):
        try:
            async with response(http, url) as r:
                result = bytearray()
                async for block in r.content.iter_chunked(128 * 1024):
                    if len(result) + len(block) > limit:
                        raise MovieError("Размер ответа источника превышает допустимый.")
                    result.extend(block)
                return bytes(result), str(r.url)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt + 1 == attempts or (isinstance(exc, aiohttp.ClientResponseError) and exc.status < 500):
                raise
            await asyncio.sleep(0.4 * (attempt + 1))


async def playlist(http, url):
    data, base = await read(http, url)
    return parse_playlist(data, base)


def parse_playlist(data, base):
    text = data.decode("utf-8-sig").strip()
    if not text.startswith("#EXTM3U"):
        raise MovieError("Вместо плейлиста сервер вернул страницу или ошибку.")
    if "#EXT-X-KEY:" in text or "#EXT-X-SESSION-KEY:" in text:
        raise MovieError("Зашифрованные потоки не поддерживаются.")
    try:
        return m3u8.loads(text, uri=base)
    except (ValueError, TypeError, IndexError, KeyError, AttributeError, m3u8.ParseError) as exc:
        raise MovieError("Не удалось разобрать плейлист.") from exc


def tracks(media, kind):
    result = []
    for item in media:
        if item.type != kind or not item.uri:
            continue
        label = item.name or item.language or kind
        if item.language and item.language != label:
            label = f"{item.language} · {label}"
        if item.channels:
            label += f" · {item.channels} кан."
        result.append(Track(label, item.absolute_uri))
    return tuple(result)


def hls_videos(master, seconds=0, subs=(), sound="В составе видео"):
    videos = {}
    for item in master.playlists:
        info = item.stream_info
        if info.codecs and ("avc1" not in info.codecs or "ac-3" in info.codecs or "ec-3" in info.codecs):
            continue
        width, height = info.resolution or (0, 0)
        bitrate = info.average_bandwidth or info.bandwidth or 0
        audio = tracks(item.media, "AUDIO") or (Track(sound),)
        captions = tracks(item.media, "SUBTITLES") + tuple(subs)
        # В одном плейлисте могут быть зеркала одного и того же качества.
        key = (width, height, audio, captions)
        url = item.absolute_uri
        if key not in videos:
            videos[key] = Video(url, height, int(seconds * bitrate / 8), audio, captions, True, width=width)
        else:
            first = videos[key]
            if url != first.url and url not in first.mirrors:
                videos[key] = replace(first, mirrors=(*first.mirrors, url))
    return sorted(videos.values(), key=lambda v: v.height, reverse=True)


def segments(pl):
    if not pl.is_endlist or not pl.segments:
        raise MovieError("Нужна завершённая запись HLS, прямые эфиры не поддерживаются.")
    urls = []
    init = pl.segments[0].init_section
    if init:
        if init.byterange:
            raise MovieError("HLS с диапазонами байтов не поддерживается.")
        urls.append(init.absolute_uri)
    for s in pl.segments:
        if (s.byterange or s.discontinuity or s.gap_tag or s.key
                or (s.init_section and s.init_section.absolute_uri) != (init and init.absolute_uri)):
            raise MovieError("Поток содержит пропуски, шифрование или смену формата.")
        urls.append(s.absolute_uri)
    return urls


async def segment(http, url):
    data, _ = await read(http, url, 24 * MIB, attempts=3)
    if not data or data.lstrip()[:1] == b"<":
        raise MovieError("Вместо фрагмента получена пустая страница или HTML.")
    return data


async def join_parts(http, urls, path, limit, workers, progress):
    total = scheduled = written = 0
    jobs, ready = {}, {}
    with path.open("xb") as out:
        try:
            while written < len(urls):
                # Пополняем свободные места сразу. Если первый фрагмент отстаёт,
                # ограничиваем запас готовых данных и число запросов вперёд.
                while (len(jobs) < workers and scheduled < min(len(urls), written + 4 * workers)
                       and total - out.tell() < 32 * MIB):
                    job = asyncio.create_task(segment(http, urls[scheduled]))
                    jobs[job] = scheduled
                    scheduled += 1
                done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                while done:
                    job = done.pop()
                    data = job.result()
                    total += len(data)
                    if total > limit:
                        raise MovieError("Запись слишком большая. Выберите качество ниже.")
                    ready[jobs.pop(job)] = data
                while written in ready:
                    out.write(ready.pop(written))
                    written += 1
                    if progress and (written % workers == 0 or written == len(urls)):
                        await progress(written, len(urls))
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
    return total


def checksum(path):
    digest = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(MIB), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def ranged(http, video, out, first, workers, progress):
    # Проверяем каждый диапазон до записи. Все запросы идут к одному зеркалу.
    url, total = str(first.url), 0
    starts = iter(range(0, video.size, RANGE_SIZE))

    async def save(r, start, end):
        nonlocal total
        if r.status != 206 or r.headers.get("Content-Range") != f"bytes {start}-{end}/{video.size}":
            raise MovieError("Сервер вернул неверный диапазон файла.")
        data = await r.content.readexactly(end - start + 1)
        if await r.content.read(1):
            raise MovieError("Сервер вернул лишние данные.")
        out.seek(start)
        out.write(data)
        total += len(data)
        if progress:
            await progress(total, video.size)

    async def worker():
        for start in starts:
            end = min(start + RANGE_SIZE, video.size) - 1
            headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
            for attempt in range(4):
                try:
                    if start == 0 and attempt == 0:
                        await save(first, start, end)
                    else:
                        async with response(http, url, headers=headers) as r:
                            await save(r, start, end)
                    break
                except (aiohttp.ClientError, asyncio.IncompleteReadError, asyncio.TimeoutError) as exc:
                    if attempt == 3 or (isinstance(exc, aiohttp.ClientResponseError) and exc.status < 500):
                        raise
                    await asyncio.sleep(0.5 * (2 ** attempt))

    jobs = [asyncio.create_task(worker()) for _ in range(workers)]
    try:
        await asyncio.gather(*jobs)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    return total


async def direct(http, video, path, limit, workers, progress):
    total = 0
    headers = {}
    if workers > 1 and video.size > 8 * MIB and video.sha1:
        headers = {"Range": f"bytes=0-{RANGE_SIZE - 1}", "Accept-Encoding": "identity"}
    async with response(http, video.url, headers=headers) as r:
        if r.content_type.startswith("text/") or (r.content_length or 0) > limit:
            raise MovieError("Источник не вернул видео подходящего размера.")
        with path.open("xb") as out:
            if r.status == 206:
                total = await ranged(http, video, out, r, workers, progress)
            else:
                async for chunk in r.content.iter_chunked(512 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise MovieError("Файл слишком большой. Выберите качество ниже.")
                    out.write(chunk)
                    if progress:
                        await progress(total, r.content_length or video.size)
    if total == 0 or (video.size and total != video.size):
        raise MovieError("Размер файла не совпал с каталогом. Повторите загрузку.")
    if video.sha1 and await asyncio.to_thread(checksum, path) != video.sha1:
        raise MovieError("Контрольная сумма не совпала. Повторите загрузку.")
    return total


async def subtitles(http, url, path):
    data, base = await read(http, url)
    if data.startswith(b"#EXTM3U"):
        parts = segments(parse_playlist(data, base))
        # WebVTT использует общую шкалу времени и может повторять реплики на границах.
        seen = set()
        cues = []
        size = 0
        for start in range(0, len(parts), 6):
            group = await asyncio.gather(*(read(http, u, MIB) for u in parts[start:start + 6]))
            for body, _ in group:
                size += len(body)
                if size > 8 * MIB:
                    raise MovieError("Слишком большой файл субтитров.")
                text = body.decode("utf-8-sig").replace("\r\n", "\n")
                for block in re.split(r"\n\s*\n", text.strip()):
                    if "-->" in block and block not in seen:
                        cues.append(block)
                        seen.add(block)
        data = ("WEBVTT\n\n" + "\n\n".join(cues) + "\n").encode()
    if b"-->" not in data:
        raise MovieError("Не удалось прочитать субтитры. Выберите другую дорожку.")
    kind = "webvtt" if data.decode("utf-8-sig", "replace").lstrip().startswith("WEBVTT") else "srt"
    path = path.with_suffix(".vtt" if kind == "webvtt" else ".srt")
    path.write_bytes(data)
    return path.name, kind


async def mux(folder, inputs, render, limit):
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-v", "error", "-xerror"]
    maps = []
    for i, (name, kind, streams) in enumerate(inputs):
        command.extend(["-protocol_whitelist", "file", "-f", kind, "-i", name])
        for stream in streams:
            maps.extend(["-map", f"{i}:{stream}"])
    codec = ["-c:v", "copy"]
    if render:
        codec = ["-vf", "subtitles=" + render, "-c:v", "libx264", "-preset", "veryfast",
                 "-threads", "4", "-crf", "21", "-fs", str(limit + 1)]
    await run_mux(folder, [*command, *maps, *codec, "-c:a", "copy", "-c:s", "mov_text"],
                  timeout=7200 if render else 600)


async def run_mux(folder, command, timeout=600):
    proc = await asyncio.create_subprocess_exec(
        *command, "-movflags", "+faststart", "-map_metadata", "-1", "movie.mp4",
        cwd=folder, stderr=asyncio.subprocess.PIPE)
    try:
        await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode:
        raise MovieError("Не удалось собрать полный MP4. Попробуйте другое качество.")


def aac_format(path):
    # Копируем звук только при однозначно совпадающем AAC-LC во всех частях.
    try:
        probe = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-protocol_whitelist", "file",
             "-f", "mov", "-i", str(path), "-map", "0:a:0", "-t", "0", "-c", "copy", "-f", "null", "-"],
            capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        return None
    stream = re.search(rb"Audio: aac \(LC\)[^,\n]*, (\d+) Hz, (mono|stereo),", probe.stderr)
    return stream.groups() if probe.returncode == 0 and stream else None


async def combine_parts(folder, count):
    names = [f"part{i+1}.mp4" for i in range(count)]
    (folder / "parts.txt").write_text("".join(f"file {name}\n" for name in names))
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
               "-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "parts.txt"]
    formats = [await asyncio.to_thread(aac_format, folder / name) for name in names]
    if formats[0] and len(set(formats)) == 1:
        try:
            # При склейке первый пакет AAC может перекрывать последний пакет предыдущей серии.
            return await run_mux(folder, [*command, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
                                           "-bsf:a", "setts=ts='max(TS,PREV_OUTDTS+1)'"])
        except MovieError:
            (folder / "movie.mp4").unlink(missing_ok=True)
    # У некоторых серий разные профили AAC. Тогда декодируем звук раздельно.
    for name in names:
        command.extend(["-protocol_whitelist", "file", "-f", "mov", "-i", name])
    audio = "".join(f"[{i+1}:a:0]" for i in range(count)) + f"concat=n={count}:v=0:a=1[sound]"
    await run_mux(folder, [*command, "-filter_complex", audio, "-map", "0:v:0", "-map", "[sound]",
                           "-c:v", "copy", "-c:a", "aac", "-b:a", "128k"])


async def download_parts(http, video, folder, limit, workers, progress):
    count = len(video.parts)
    for i, part in enumerate(video.parts):
        async def report(done, total):
            if total:
                await progress(i * total + done, count * total)

        path = await download(http, part, folder / f"part{i+1}.mp4", limit=limit, workers=workers,
                              progress=report if progress else None)
        limit -= path.stat().st_size
    await combine_parts(folder, count)


async def download(http, video: Video, output: Path, *, audio=0, sub=None, burn=False, workers=6,
                   limit=MAX_FILE, progress=None):
    """Сохраняет проверенный MP4 без перезаписи. Номера дорожек начинаются с нуля."""
    if not 1 <= workers <= 12 or not 0 <= audio < len(video.audio):
        raise MovieError("Неверное число загрузок или номер озвучки.")
    if (burn and sub is None) or (sub is not None and not 0 <= sub < len(video.subs)):
        raise MovieError("Нет такой дорожки субтитров.")
    if video.size > limit:
        raise MovieError("Запись превышает лимит. Выберите качество ниже.")
    output = Path(output)
    if output.exists():
        raise MovieError("Файл с таким именем уже существует.")
    output.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(output.parent).free < 2 * video.size + 32 * MIB:
        raise MovieError("Не хватает места для загрузки и сборки фильма.")
    with TemporaryDirectory(dir=output.parent) as temp:
        folder = Path(temp)
        if video.parts:
            await download_parts(http, video, folder, limit, workers, progress)
        elif video.hls:
            urls = (video.url, *video.mirrors[:2])
            for url in urls:
                try:
                    pl = await playlist(http, url)
                    used = await join_parts(http, segments(pl), folder / "video", limit, workers, progress)
                    break
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    if url == urls[-1]:
                        raise
                    (folder / "video").unlink(missing_ok=True)
            kind = "mov" if pl.segments[0].init_section else "mpegts"
        else:
            used = await direct(http, video, folder / "video", limit, workers, progress)
            kind = "mov"
        if not video.parts:
            audio_url = video.audio[audio].url
            inputs = [("video", kind, ["v:0"] if audio_url else ["v:0", "a:0?"])]
            if audio_url:
                pl = await playlist(http, audio_url)
                await join_parts(http, segments(pl), folder / "audio", limit - used, workers, None)
                kind = "mov" if pl.segments[0].init_section else "aac" if pl.segments[0].uri.endswith(".aac") else "mpegts"
                inputs.append(("audio", kind, ["a:0"]))
            render = None
            if sub is not None:
                name, kind = await subtitles(http, video.subs[sub].url, folder / "subs")
                if burn:
                    render = name
                else:
                    inputs.append((name, kind, ["s:0"]))
            await mux(folder, inputs, render, limit)
        result = folder / "movie.mp4"
        if not 0 < result.stat().st_size <= limit:
            raise MovieError("Итоговый MP4 не помещается в лимит. Выберите качество ниже.")
        os.link(result, output)
    return output

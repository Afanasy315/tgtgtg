"""Загрузка публичных видео TikTok. Python 3.10+ и FFmpeg для проверки логотипа."""

import argparse
import gzip
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from http.client import HTTPException
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

try:
    from urllib3 import PoolManager
    from urllib3.exceptions import HTTPError as TransportError, TimeoutError as TransportTimeout
except ImportError:  # Отдельный скрипт работает и с одним urllib.request.
    PoolManager = None
    TransportError = URLError
    TransportTimeout = TimeoutError


class DownloadError(Exception):
    """Не удалось получить видео по указанной ссылке."""


_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36")
_POST = re.compile(r"/(@[\w.-]+|share)/video/([0-9]{10,22})/?", re.ASCII)
_CDN = (".tiktok.com", ".tiktokcdn.com", ".tiktokcdn-us.com", ".tiktokcdn-eu.com", ".tiktokv.com")
_SCRIPT = re.compile(
    rb"""<script\b[^>]*\bid=["'](__UNIVERSAL_DATA_FOR_REHYDRATION__|SIGI_STATE)["'][^>]*>(.*?)</script>""",
    re.S,
)


def _page(text):
    match = re.search(r'''https?://[^\s<>"']+''', text, re.I)
    link = match[0] if match else "https://" + text.strip()
    try:
        url = urlsplit(link.rstrip(".,!;:)]}»"))
    except ValueError:
        raise DownloadError("Некорректная ссылка.") from None
    host = url.netloc.lower()
    if host in ("www.tiktok.com", "m.tiktok.com", "tiktok.com"):
        post = _POST.fullmatch(url.path)
        if post:
            return f"https://www.tiktok.com/{post[1]}/video/{post[2]}", post[2]
        if re.fullmatch(r"/t/[\w-]+/?", url.path, re.ASCII):
            return "https://www.tiktok.com" + url.path, None
    if host in ("vt.tiktok.com", "vm.tiktok.com") and re.fullmatch(r"/[\w-]+/?", url.path, re.ASCII):
        return f"https://{host}{url.path}", None
    raise DownloadError("Нужна ссылка на видео TikTok. Для устаревшей короткой ссылки скопируйте полную.")


def _media_url(link):
    try:
        url = urlsplit(link)
    except ValueError:
        return False
    return (url.scheme == "https" and re.fullmatch("[a-z0-9.-]+", url.netloc)
            and url.hostname.endswith(_CDN)
            and url.hostname not in ("www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com", "m.tiktok.com")
            and not url.path.endswith("/media-video-hvc1/")
            and not re.search(r"/playwm/|[?&](?:watermark|wm|download)=(?:1|true)\b", link, re.I))


class _KeepAlive(HTTPSHandler):
    # Между роликами переиспользуем TLS-соединения. У каждого ролика свои cookies.
    pool = PoolManager(num_pools=8, maxsize=2) if PoolManager else None

    def https_open(self, req):
        if self.pool is None or req.has_proxy() or req.host != urlsplit(req.full_url).netloc:
            return super().https_open(req)
        response = self.pool.request(
            "GET", req.full_url, headers=dict(req.header_items()), timeout=req.timeout,
            preload_content=False, decode_content=False, redirect=False, retries=False,
        )
        # Редиректы и cookies обрабатывает urllib.request после проверки адреса.
        response.url = req.full_url
        response.code = response.status
        response.msg = response.reason
        return response


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _media_url(req.full_url):
            if not _media_url(newurl):
                raise DownloadError("Недопустимое перенаправление видеопотока.")
        else:
            newurl, _ = _page(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _video(html, video_id):
    for script in _SCRIPT.finditer(html):
        try:
            data = json.loads(script[2])
            if script[1] == b"SIGI_STATE":
                item = data["ItemModule"][video_id]
            else:
                detail = data["__DEFAULT_SCOPE__"]["webapp.video-detail"]
                item = detail["itemInfo"]["itemStruct"]
            if str(item["id"]) != video_id or item.get("privateItem") or item.get("imagePost"):
                continue
            if isinstance(item["video"], dict):
                return item["video"]
        except (ValueError, TypeError, KeyError):
            continue
    raise DownloadError("TikTok не отдал данные видео. Проверьте, что ролик открывается без входа.")


def _number(value):
    # TikTok передаёт размеры как числа или десятичные строки.
    return int(value) if re.fullmatch(r"[0-9]{1,12}", str(value)) else 0


def _sources(video, best):
    if video.get("hasWatermark"):
        return
    variants = []
    streams = video.get("bitrateInfo")
    if not isinstance(streams, list):
        streams = []
    for stream in streams:
        if not isinstance(stream, dict) or stream.get("Format", "mp4") != "mp4":
            continue
        addr = stream.get("PlayAddr")
        if not isinstance(addr, dict) or stream.get("CodecType", "h264") != "h264":
            continue
        if stream.get("HasWatermark") or addr.get("HasWatermark"):
            continue
        size = _number(addr.get("DataSize"))
        if isinstance(addr.get("UrlList"), list):
            pixels = _number(addr.get("Width")) * _number(addr.get("Height"))
            variants.append((pixels, size, addr["UrlList"]))
    variants.sort(key=lambda v: (-v[0], -v[1]) if best else (not v[1], v[1]))
    play = video.get("playAddr")
    primary = play if isinstance(play, list) else [play]
    struct = video.get("PlayAddrStruct") or {}
    if isinstance(struct, dict) and isinstance(struct.get("UrlList"), list):
        primary = primary + struct["UrlList"]
    variants.append((0, _number(video.get("size")), primary))

    # downloadAddr может содержать логотип TikTok даже при том же разрешении.
    seen = set()
    for _, size, links in variants:
        for link in links:
            if isinstance(link, dict):
                link = link.get("src")
            if not isinstance(link, str) or not link:
                continue
            if link.startswith("//"):
                link = "https:" + link
            if link not in seen and link != video.get("downloadAddr") and _media_url(link):
                yield link, size
                seen.add(link)
                if len(seen) == 3:
                    return


def _valid_mp4(path):
    # Проверяем границы контейнера без декодирования и чтения всего файла.
    with path.open("rb") as file:
        length = os.fstat(file.fileno()).st_size
        boxes = set()
        while file.tell() < length:
            header = file.read(8)
            size = int.from_bytes(header[:4], "big")
            kind = header[4:]
            if len(header) != 8 or (not boxes and kind != b"ftyp"):
                return False
            if size == 1:
                size = int.from_bytes(file.read(8), "big") - 8
            if size < 8 or size - 8 > length - file.tell():
                return False
            boxes.add(kind)
            file.seek(size - 8, 1)
        return file.tell() == length and {b"moov", b"mdat"} <= boxes


def _fetch(client, url, page, path, size):
    request = Request(url, headers={"Referer": page})
    with client.open(request, timeout=8) as response, path.open("wb") as file:
        length = _number(response.headers.get("Content-Length"))
        if response.status != 200 or (size and length and length != size):
            raise DownloadError("Сервер вернул ответ неверного размера.")
        while chunk := response.read(256 * 1024):
            if not file.tell() and chunk[4:8] != b"ftyp":
                raise DownloadError("Вместо видео сервер вернул другой файл.")
            file.write(chunk)
        if (size or length) and file.tell() != (size or length):
            raise DownloadError("Сервер вернул неполное видео.")
    if not _valid_mp4(path):
        raise DownloadError("Сервер не вернул целый файл MP4.")


def _has_logo(rgb):
    # У стандартной ноты TikTok два вертикальных участка с голубым и красным краями.
    runs = [0] * 288
    columns = (*range(4, 54), *range(234, 284))
    for row in range(0, len(rgb), 288 * 3):
        for x in columns:
            i = row + 3 * x
            if (min(rgb[i + 1], rgb[i + 2]) - rgb[i] > 30
                    and min(rgb[i + 6:i + 9]) > 185 and rgb[i + 12] - rgb[i + 13] > 55):
                runs[x] += 1
                if x >= 10 and runs[x] >= 5 and max(runs[x - 10:x - 5]) >= 2:
                    return True
            else:
                runs[x] = 0
    return False


def _ffmpeg():
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        raise DownloadError("Для проверки логотипа установите FFmpeg или пакет imageio-ffmpeg.") from None


def _check_logo(path, ffmpeg):
    # shortcut: один ранний кадр не выявит логотип, появляющийся только позже.
    try:
        frame = subprocess.check_output([
            ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-ss", "0.3",
            "-protocol_whitelist", "file,pipe", "-f", "mov", "-i", str(path),
            "-frames:v", "1", "-vf", "scale=288:512:force_original_aspect_ratio=decrease:flags=area,"
                                     "pad=288:512:(ow-iw)/2:(oh-ih)/2",
            "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ], stderr=subprocess.DEVNULL, timeout=5)
    except (subprocess.SubprocessError, OSError) as exc:
        raise DownloadError("Не удалось проверить кадр с помощью FFmpeg.") from exc
    if len(frame) != 288 * 512 * 3:
        raise DownloadError("Не удалось прочитать кадр видео.")
    if _has_logo(frame):
        raise DownloadError("На проверочном кадре обнаружен логотип TikTok.")


def _reason(exc):
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, DownloadError):
        return str(exc)
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, socket.gaierror) or isinstance(exc.__cause__, socket.gaierror):
        return "Не удалось определить адрес сервера TikTok. Проверьте сеть и DNS."
    if isinstance(reason, (TimeoutError, TransportTimeout)):
        return "Истекло время ожидания ответа от TikTok."
    return "Ошибка соединения с TikTok."


def _cached(path, ffmpeg):
    if not path.exists():
        return False
    if path.is_symlink() or not path.is_file() or not _valid_mp4(path):
        raise DownloadError(f"Путь {path} уже занят. Выберите другую папку.")
    _check_logo(path, ffmpeg)
    return True


_recent = {}


def _identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def download(url: str, directory="downloads", *, best=False) -> Path:
    """Скачать один ролик и вернуть путь к MP4. Повторно использовать готовый файл."""
    page, video_id = _page(url)
    directory = Path(directory)
    key = (directory.absolute(), video_id or page, best)
    cached = _recent.get(key)
    if cached:
        name, identity, expires = cached
        path = directory / name
        if perf_counter() < expires and _identity(path) == identity:
            return path

    path = _download(page, video_id, directory, best)
    identity = _identity(path)
    if identity:
        if len(_recent) >= 128:
            _recent.clear()
        _recent[key] = (path.name, identity, perf_counter() + 600)
    return path


def _download(page, video_id, directory, best):
    suffix = "-hq.mp4" if best else ".mp4"
    ffmpeg = _ffmpeg()

    target = directory / (video_id + suffix) if video_id else None
    if target and _cached(target, ffmpeg):
        return target

    client = build_opener(_Redirect(), HTTPCookieProcessor(), _KeepAlive())
    client.addheaders = [("User-Agent", _UA)]
    try:
        request = Request(page, headers={"Accept-Encoding": "gzip", "Accept": "text/html"})
        with client.open(request, timeout=8) as response:
            page, resolved_id = _page(response.url)
            if not resolved_id or (video_id and video_id != resolved_id):
                raise DownloadError("Ссылка не ведёт на запрошенный ролик.")
            if target is None:
                target = directory / (resolved_id + suffix)
                if _cached(target, ffmpeg):
                    return target
            body = response
            if response.headers.get("Content-Encoding") == "gzip":
                body = gzip.GzipFile(fileobj=response)
            video = _video(body.read(4 * 1024 * 1024), resolved_id)
    except (OSError, HTTPException, EOFError, TransportError) as exc:
        raise DownloadError(f"Не удалось открыть страницу TikTok. {_reason(exc)}") from exc

    directory.mkdir(parents=True, exist_ok=True)
    error = "TikTok не предоставил MP4 без водяного знака."
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as tmp:
        partial = Path(tmp.name)
    try:
        for link, size in _sources(video, best):
            try:
                _fetch(client, link, page, partial, size)
            except (DownloadError, URLError, HTTPException, TimeoutError, ConnectionError, TransportError) as exc:
                error = _reason(exc)
                continue
            _check_logo(partial, ffmpeg)
            os.link(partial, target)
            return target
        raise DownloadError(error)
    finally:
        partial.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Скачать публичное видео TikTok в MP4.")
    parser.add_argument("url", nargs="?", help="ссылка или текст из «Поделиться»")
    parser.add_argument("-o", "--output", default="downloads", help="папка для видео")
    parser.add_argument("--best", action="store_true", help="предпочесть максимальное качество H.264")
    args = parser.parse_args()
    while True:
        try:
            link = args.url if args.url is not None else input("Ссылка TikTok (Enter — выход) > ")
            if not link.strip():
                return 0
            start = perf_counter()
            path = download(link, args.output, best=args.best)
            print(f"{path.resolve()}  ·  {path.stat().st_size / 1e6:.2f} МБ  ·  {perf_counter() - start:.2f} с")
        except (EOFError, KeyboardInterrupt):
            return 0
        except (DownloadError, OSError) as exc:
            print(f"Ошибка загрузки. {exc}", file=sys.stderr)
            if args.url is not None:
                return 1
        if args.url is not None:
            return 0


if __name__ == "__main__":
    sys.exit(main())

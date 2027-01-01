"""Модуль подключается только для операций, которым нужен yt-dlp."""

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from time import perf_counter

from curl_cffi import CurlShare, requests
from yt_dlp import YoutubeDL
from yt_dlp.extractor import get_info_extractor, rutube, soundcloud, vk
from yt_dlp.networking._curlcffi import CurlCFFIRH
from yt_dlp.utils import DownloadError, parse_qs

from .client import Download, Format, Formats
from .routing import Route

LOG = logging.getLogger('fastdl')
LOG.addHandler(logging.NullHandler())
LOG.propagate = False
SC_STREAM = re.compile(r'((?:hls|http)_(?:aac|mp3|opus))(?:_|$)')


class SoundcloudIE(soundcloud.SoundcloudIE):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._HEADERS = {}

    def _extract_thumbnails(self, info):
        # Проверка расширения оригинала обложки требует отдельного сетевого запроса.
        return []

    def _extract_info_dict(self, info, *args, **kwargs):
        # Для выбранного потока не запрашиваем ссылку на оригинал и наоборот.
        selected = self.get_param('format') or ''
        if selected == 'download':
            info = {**info, 'media': {}}
        elif SC_STREAM.match(selected):
            info = {**info, 'downloadable': False}
        return super()._extract_info_dict(info, *args, **kwargs)


class RutubeIE(rutube.RutubeIE):
    def _real_extract(self, url):
        video_id, query = self._match_id(url), parse_qs(url)
        # Оба метода yt-dlp меняют query и не зависят от ответа друг друга.
        with ThreadPoolExecutor(1) as pool:
            metadata = pool.submit(self._download_and_extract_info, video_id, query.copy())
            formats, subs = self._download_and_extract_formats_and_subtitles(video_id, query)
            return {**metadata.result(), 'formats': formats, 'subtitles': subs}


class VKIE(vk.VKIE):
    # При выборе конкретного потока не читаем неиспользуемые манифесты.
    def _extract_m3u8_formats_and_subtitles(self, *args, **kwargs):
        if re.fullmatch(r'url[0-9]+|dash_sep-[0-9]+', self.get_param('format') or ''):
            return [], {}
        return super()._extract_m3u8_formats_and_subtitles(*args, **kwargs)

    def _extract_mpd_formats_and_subtitles(self, *args, **kwargs):
        if re.fullmatch(r'url[0-9]+|hls[_a-z]*-[0-9]+', self.get_param('format') or ''):
            return [], {}
        return super()._extract_mpd_formats_and_subtitles(*args, **kwargs)


def load_session(dl, filename, key):
    domains = {
        'Youtube': ('youtube.com', 'youtu.be'), 'VK': ('vk.com', 'vk.ru', 'vkvideo.ru'),
        'Soundcloud': ('soundcloud.com',), 'Rutube': ('rutube.ru',),
    }[key]
    jar = MozillaCookieJar(str(filename))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except (OSError, ValueError, AssertionError):
        raise ValueError('Не удалось прочитать файл cookies в формате Netscape') from None
    for cookie in jar:
        domain = cookie.domain.lstrip('.').lower()
        if any(domain == host or domain.endswith('.' + host) for host in domains):
            if cookie.expires == 0:
                cookie.expires = None
            if not cookie.is_expired():
                dl.cookiejar.set_cookie(cookie)
    if not len(dl.cookiejar):
        raise ValueError('Нет действующих cookies для выбранного сервиса')


class BoundCurlRH(CurlCFFIRH):
    def _create_instance(self, cookiejar=None):
        # Фрагменты одной записи используют общий кэш DNS и TLS, но свои соединения.
        route = Route(proxy=self.proxies.get('all'))
        return requests.Session(cookies=cookiejar, curl_share=CurlShare(), trust_env=False,
                                curl_options=route.curl_options)


class RoutedDL(YoutubeDL):
    first_download = None

    def build_request_director(self, handlers, preferences=None):
        # Только этот обработчик передаёт if!<имя> в libcurl, включая запросы фрагментов.
        return super().build_request_director([BoundCurlRH])

    def dl(self, name, info, subtitle=False, test=False):
        if info.get('is_live') or info.get('protocol') not in (
                'http', 'https', 'm3u8', 'm3u8_native', 'http_dash_segments'):
            raise DownloadError('Поддерживаются только записи HTTP, HLS или DASH без прямых эфиров')
        if self.first_download is None:
            self.first_download = perf_counter()
        if (info['protocol'] in ('m3u8', 'm3u8_native') and not subtitle and not test
                and not info.get('impersonate') and not info.get('has_drm')
                and not info.get('section_start') and not info.get('section_end')):
            from .hls import PooledHlsFD
            fd = PooledHlsFD(self, self.params)
            for hook in self._progress_hooks:
                fd.add_progress_hook(hook)
            item = self._copy_infodict(info)
            item['http_headers'] = self._calc_headers(item)
            return fd.download(name, item)
        return super().dl(name, info, subtitle=subtitle, test=test)


def downloader(route, fragments, output, audio=False, format_id=None, progress_hook=None):
    suffix = '-audio' if audio else f'-{format_id}' if format_id else ''
    options = {
        'source_address': route.source_address, 'proxy': route.proxy or '', 'socket_timeout': 15,
        'concurrent_fragment_downloads': fragments, 'external_downloader': 'native',
        'buffersize': 128 * 1024, 'noresizebuffer': True,
        # Если HLS нельзя прочитать встроенным загрузчиком, ffmpeg не должен выйти в сеть.
        'external_downloader_args': {'ffmpeg_i': ['-protocol_whitelist', 'file,pipe']},
        'noplaylist': True, 'overwrites': False, 'skip_unavailable_fragments': False,
        'retries': 2, 'fragment_retries': 2, 'extractor_retries': 1,
        'quiet': True, 'noprogress': True, 'logger': LOG, 'check_formats': False,
        'cachedir': os.environ.get('FASTDL_CACHE', str(Path.home() / '.cache' / 'fastdl')),
        'js_runtimes': {'node': {}, 'deno': {}},
        'paths': {'home': str(output)},
        'outtmpl': f'%(title).100B [%(extractor_key)s-%(id)s{suffix}].%(ext)s',
    }
    if progress_hook is not None:
        # В исходном событии yt-dlp есть адреса потоков и заголовки сессии.
        fields = ('status', 'downloaded_bytes', 'total_bytes', 'total_bytes_estimate',
                  'speed', 'eta', 'elapsed', 'fragment_index', 'fragment_count')
        options['progress_hooks'] = [lambda event: progress_hook({k: event[k] for k in fields if k in event})]
    if format_id:
        options['format'] = format_id
        # yt-dlp запрашивает URL каждого варианта отдельным вызовом API SoundCloud.
        if match := SC_STREAM.match(format_id):
            options['extractor_args'] = {'soundcloud': {'formats': [match[1]]}}
    if audio:
        options.update(format='ba/b', postprocessors=[{'key': 'FFmpegExtractAudio', 'preferredcodec': 'best'}])
    return RoutedDL(options, auto_init=False)


def extract(key, url, route, args):
    ie = {'Soundcloud': SoundcloudIE, 'Rutube': RutubeIE, 'VK': VKIE}.get(key) or get_info_extractor(key)
    format_id = getattr(args, 'format_id', None)
    cookies = getattr(args, 'cookies', None)
    if not ie.suitable(url):
        raise ValueError('Нужна полная ссылка на отдельную запись, без ссылки на подборку или профиль')
    start = perf_counter()
    with downloader(route, args.fragments, args.output, args.audio, format_id, getattr(args, 'progress_hook', None)) as dl:
        download = args.command == 'get'
        if download and not cookies:
            # Храним путь и размер, не записываем ссылку с приватными параметрами.
            cache_key = sha256(repr((url, args.audio, format_id, str(args.output.resolve()))).encode()).hexdigest()
            record = dl.cache.load('completed', cache_key)
            if isinstance(record, dict) and isinstance(record.get('path'), str):
                path = Path(record['path'])
                if path.is_file() and path.stat().st_size == record.get('size'):
                    return Download(path, cached=True)
        if cookies:
            if not url.startswith('https://'):
                raise ValueError('Для cookies нужна ссылка HTTPS')
            load_session(dl, cookies, 'VK' if key == 'VKWallPost' else key)
        dl.add_info_extractor(ie())
        try:
            if key == 'VKWallPost':
                post = dl.extract_info(url, download=False, process=False)
                videos = [item['url'] for item in post.get('entries', [])
                          if item.get('ie_key') == 'VK' and VKIE.suitable(item.get('url') or '')]
                if len(videos) != 1:
                    raise ValueError(f'В посте найдено видео VK: {len(videos)}. Нужна ссылка на отдельный ролик')
                url = videos[0]
                dl.add_info_extractor(VKIE())
            result = dl.extract_info(url, download=download)
        except DownloadError as exc:
            raise ValueError(str(exc)) from exc
        if not result:
            raise ValueError('Сервис не вернул запись')
        title = result['title']
        if args.command == 'info':
            return title
        if args.command == 'formats':
            formats = result.get('formats') or []
            choices = []
            for f in formats:
                kind = 'аудио' if f.get('vcodec') == 'none' else (f.get('resolution') or '?')
                if f.get('acodec') == 'none':
                    kind += ' без звука'
                choices.append(Format(f['format_id'], kind))
            return Formats(title, tuple(choices))
        saved = (result.get('requested_downloads') or [result])[0].get('filepath')
        if not saved or not Path(saved).is_file():
            raise ValueError('Загрузчик не подтвердил сохранение файла')
        path = Path(saved).absolute()
        if not cookies:
            dl.cache.store('completed', cache_key, {'path': str(path), 'size': path.stat().st_size})
        if dl.first_download is None:
            return Download(path, cached=True)
        return Download(path, extract_seconds=dl.first_download - start,
                        download_seconds=perf_counter() - dl.first_download)

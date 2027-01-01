"""Программный интерфейс FastDL. Команды возвращают данные и не пишут в терминал."""

import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi import CurlInfo, requests

from .links import TRACK_URI, find_links
from .routing import RU, FastDLError, load_routes, select

DEFAULT_FRAGMENTS = 12

PAGES = {
    'VK': 'https://vk.com/',
    'VK Видео': 'https://vkvideo.ru/',
    'VK Музыка': 'https://vk.com/music',
    'Яндекс Музыка': 'https://music.yandex.ru/',
    'SoundCloud': 'https://soundcloud.com/',
    'RuTube': 'https://rutube.ru/',
    'YouTube': 'https://www.youtube.com/',
    'Spotify': 'https://open.spotify.com/',
}
EXTRACTORS = {'VK Видео': 'VK', 'Пост VK': 'VKWallPost', 'RuTube': 'Rutube', 'YouTube': 'Youtube', 'SoundCloud': 'Soundcloud'}
OEMBED = {
    'YouTube': 'https://www.youtube.com/oembed',
    'SoundCloud': 'https://soundcloud.com/oembed',
    'Spotify': 'https://open.spotify.com/oembed',
}
USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36'


def service(url):
    if not isinstance(url, str):
        raise ValueError('Нужна ссылка в виде строки')
    if TRACK_URI.fullmatch(url):
        return 'Spotify'
    p = urlsplit(url)
    if (p.scheme not in ('https', 'http') or p.username is not None or p.port is not None
            or '\\' in url or any(c.isspace() or not c.isprintable() for c in url)):
        raise ValueError('Нужна обычная ссылка HTTP(S) без логина и порта')
    host = (p.hostname or '').removeprefix('www.')
    if host in ('vk.com', 'm.vk.com', 'vk.ru', 'm.vk.ru', 'music.vk.com', 'music.vk.ru'):
        if host.startswith('music.') or p.path.startswith(('/music', '/audio', '/artist/', '/podcast')):
            return 'VK Музыка'
        if p.path.startswith(('/video', '/clip')) or re.search(r'(?:^|&)z=(?:video|clip)', p.query):
            return 'VK Видео'
        if p.path.startswith('/wall') or re.search(r'(?:^|&)w=wall', p.query):
            return 'Пост VK'
        return 'VK'
    if host in ('vkvideo.ru', 'm.vkvideo.ru', 'vksport.vkvideo.ru'):
        return 'VK Видео'
    if re.fullmatch(r'music\.yandex\.(ru|by|kz|com)', host):
        return 'Яндекс Музыка'
    if host in ('youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be', 'youtube-nocookie.com'):
        return 'YouTube'
    if host in ('soundcloud.com', 'm.soundcloud.com', 'on.soundcloud.com'):
        return 'SoundCloud'
    if host == 'rutube.ru':
        return 'RuTube'
    if host in ('open.spotify.com', 'spotify.link'):
        return 'Spotify'
    raise ValueError('Домен не поддерживается')


def clean(text):
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())


def valid_format_id(value):
    # Специальные селекторы yt-dlp могут выбрать другой поток или сразу несколько.
    return (bool(re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', value))
            and not re.fullmatch(r'all|mergeall|(?:best|worst|b|w)(?:video|audio|v|a)?', value))


def page_title(response, site):
    dest = urlsplit(response.url)
    match = re.search(r'<title\b[^>]*>(.*?)</title>', response.text, re.I | re.S)
    title = clean(html.unescape(match[1])) if match else ''
    if site in RU and (
        dest.hostname in ('login.vk.ru', 'id.vk.com', 'id.vk.ru', 'passport.yandex.ru')
        or (site == 'VK Музыка' and ((dest.path == '/' and dest.hostname in ('vk.com', 'vk.ru'))
                                    or 'Добро пожаловать' in title))
    ):
        return 'требуется вход'
    if 'captcha' in dest.path.lower() or 'вы не робот' in title.lower():
        return 'проверка на робота'
    return title


def quick_info(site, url, route, check=False):
    endpoint, params = url, {}
    if not check and site in OEMBED:
        endpoint, params = OEMBED[site], {'url': url, 'format': 'json'}
    elif not check and site == 'RuTube':
        match = re.search(r'/(?:video|embed)/([0-9a-f]{32})(?:/|$)', urlsplit(url).path)
        if not match:
            raise ValueError('Нужна публичная ссылка на отдельное видео RuTube')
        endpoint, params = f'https://rutube.ru/api/video/{match[1]}/', {'format': 'json'}
    with requests.Session(interface=route.source_address, curl_options=route.curl_options, trust_env=False,
                          curl_infos=[CurlInfo.NAMELOOKUP_TIME], headers={'User-Agent': USER_AGENT}) as session:
        response = session.get(endpoint, params=params, timeout=15, max_redirects=6)
    response.raise_for_status()
    if check:
        dns = response.infos[CurlInfo.NAMELOOKUP_TIME]
        return f'HTTP {response.status_code} · DNS {dns:.2f} с · {page_title(response, site)[:90]}'
    if params:
        data = response.json()
        title = data.get('title') if isinstance(data, dict) else None
    else:
        title = page_title(response, site)
        if title in ('требуется вход', 'проверка на робота'):
            raise ValueError(title)
    if not isinstance(title, str) or not clean(title):
        raise ValueError('Сервис не вернул название записи')
    return clean(title)


@dataclass(frozen=True)
class Format:
    id: str
    description: str


@dataclass(frozen=True)
class Formats:
    title: str
    formats: tuple[Format, ...]


@dataclass(frozen=True)
class Download:
    path: Path
    cached: bool = False
    extract_seconds: float | None = None
    download_seconds: float | None = None


@dataclass(frozen=True)
class _Request:
    command: str
    output: Path
    fragments: int
    audio: bool
    format_id: str | None
    cookies: Path | None
    rss: str | None
    progress_hook: Callable[[dict], None] | None


def safe_error(exc):
    text = re.sub(r'(?i)(?:https?|socks5h?)://\S+', '[URL]', clean(str(exc)))
    if 'Sign in to confirm' in text:
        return 'YouTube требует входа и подтверждения, что вы не робот'
    if 'по решению правообладателя или у вас включён VPN' in text:
        return ('RuTube отказал в доступе. Сервис указал две возможные причины — '
                'ограничение правообладателя или VPN. Точную причину он не сообщил.')
    return text[:250]


class FastDL:
    """Загрузчик для приложения или бота. Создайте клиент один раз при запуске.

    Без настроек FastDL() использует сеть операционной системы. Если для всего
    компьютера уже включён VPN, системная сеть тоже может идти через него.
    Сам FastDL не создаёт VPN и не включает его.

    Как подключить библиотеку и проверить выбор сети без скачивания

    >>> from fastdl import FastDL
    >>> client = FastDL(routes={})
    >>> client.route_for("https://vkvideo.ru/")
    'system'

    Для загрузки вызовите saved = client.download(url). Файл лежит в saved.path.
    Ошибки доступа и конфигурации можно перехватить через FastDLError.

    Укажите один способ настройки сети при создании клиента.
    • FastDL() читает FASTDL_CONFIG и переменные FASTDL_*, если они заданы.
    • FastDL(config="routes.local.toml") читает выбранный файл. Переменные
      окружения для отдельных маршрутов могут заменить значения из файла.
    • FastDL(routes={...}) берёт маршруты только из словаря. Пустой словарь
      выбирает системную сеть и игнорирует настройки маршрутов FastDL.

    После изменения настроек создайте клиент заново. См. fastdl/example.py.
    """

    def __init__(self, *, routes: dict[str, str] | None = None, config: str | Path | None = None,
                 output: str | Path = 'downloads', fragments: int = DEFAULT_FRAGMENTS):
        if type(fragments) is not int or not 1 <= fragments <= 16:
            raise FastDLError('Количество фрагментов должно быть от 1 до 16')
        self._routes = load_routes(routes, config)
        self.output = Path(output).expanduser().absolute()
        self.fragments = fragments

    def route_for(self, url: str) -> str:
        """Показать маршрут без пароля и запросов к сайту. Для проверки связи вызовите check(url)."""
        try:
            return select(self._routes, service(url)).label
        except ValueError as exc:
            raise FastDLError(safe_error(exc)) from None

    def check(self, url: str) -> str:
        """Запросить страницу и вернуть её статус. Страница входа тоже может вернуть HTTP 200."""
        return self._run('check', url)

    def info(self, url: str) -> str:
        """Получить название без сохранения записи."""
        return self._run('info', url)

    def links(self, url: str) -> dict[str, str]:
        """Найти страницы релиза по ссылке Spotify или spotify:track:ID.

        Словарь содержит названия площадок и ссылки для прослушивания. Только
        ID трека отправляется Songlink и artist.tools через маршрут spotify.
        Аудио не запрашивается. Для бота используйте await asyncio.to_thread(client.links, url).
        """
        return self._run('links', url)

    def formats(self, url: str, *, cookies: str | Path | None = None, rss: str | None = None) -> Formats:
        """Вернуть название и варианты записи. У каждого элемента результата .formats есть .id и .description."""
        return self._run('formats', url, cookies=cookies, rss=rss)

    def download(self, url: str, *, format_id: str | None = None, audio: bool = False,
                 cookies: str | Path | None = None, rss: str | None = None,
                 progress_hook: Callable[[dict], None] | None = None) -> Download:
        """Сохранить разрешённую запись в папку output. Предварительный вызов info или formats не нужен.

        По умолчанию формат выбирается автоматически. Для конкретного потока передайте
        format_id из client.formats(url).formats, для одного звука — audio=True.
        Эти параметры взаимоисключающие. cookies принимает путь к локальному файлу
        сессии, rss — адрес открытой ленты издателя подкаста.

        Поле .path содержит абсолютный путь. Если .cached равно True, файл уже был на диске.
        progress_hook(event) получает словарь со статусом, числом байтов и, если известно, скоростью и ETA.
        В асинхронном боте используйте await asyncio.to_thread(client.download, url).
        """
        return self._run('get', url, format_id=format_id, audio=audio, cookies=cookies, rss=rss,
                         progress_hook=progress_hook)

    def _run(self, command, url, *, format_id=None, audio=False, cookies=None, rss=None, progress_hook=None):
        if format_id is not None and (audio or not isinstance(format_id, str) or not valid_format_id(format_id)):
            raise FastDLError('Укажите один ID формата без режима аудио')
        if rss is not None and (not rss or cookies is not None or format_id or audio):
            raise FastDLError('Для RSS нужен адрес ленты без cookies, выбора формата и режима аудио')
        try:
            site = service(url)
            if command == 'links' and site != 'Spotify':
                raise ValueError('Для links нужна ссылка на отдельный трек Spotify')
            if uri := TRACK_URI.fullmatch(url):
                url = f'https://open.spotify.com/track/{uri[1]}'
            route = select(self._routes, site)
            if command == 'links':
                return find_links(url, route, USER_AGENT)
            args = _Request(command, self.output, self.fragments, audio, format_id,
                            Path(cookies).expanduser() if cookies is not None else None, rss, progress_hook)
            if rss:
                from .podcasts import episode_name, fetch_episode
                publisher = select(self._routes, 'RSS')
                title = episode_name(site, url, quick_info(site, url, route))
                return fetch_episode(title, args, publisher)
            if command == 'check' or (command == 'info' and site != 'VK Видео'):
                return quick_info(site, url, route, check=command == 'check')
            if site in EXTRACTORS:
                from .media import extract
                return extract(EXTRACTORS[site], url, route, args)
            if site == 'Spotify':
                raise FastDLError('Аудиофайл трека Spotify недоступен. Для поиска релиза используйте links, '
                                  'для разговорного выпуска укажите --rss с лентой издателя')
            if site in ('VK Музыка', 'Яндекс Музыка'):
                raise FastDLError('У этой страницы нет поддерживаемой прямой загрузки. Для треков доступна команда info')
            raise FastDLError('Укажите ссылку на видео, клип или отдельный пост VK')
        except (ValueError, OSError, requests.RequestsError) as exc:
            raise FastDLError(safe_error(exc)) from None

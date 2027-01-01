"""Поиск страниц релиза по ID Spotify. Запрашивается только HTML двух каталогов."""

import re
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlsplit

from curl_cffi import CurlOpt, requests

TRACK_URI = re.compile(r'spotify:track:([A-Za-z0-9]{22})')
TRACK_PATH = re.compile(r'/(?:intl-[a-zA-Z-]+/)?(?:embed/)?track/([A-Za-z0-9]{22})/?')
CATALOGS = ('https://song.link/s/', 'https://www.artist.tools/listen/')

# Выводим только страницы площадок. Рекламу, внешние редиректы и адреса медиа пропускаем.
PLATFORMS = {
    'music.amazon.com': ('Amazon Music', r'/albums/[A-Za-z0-9]+'),
    'music.apple.com': ('Apple Music', r'/(?:[a-z]{2}/)?(?:album|song)/(?:[^/]+/)?\d+'),
    'music.yandex.ru': ('Яндекс Музыка', r'/(?:album/\d+/)?track/\d+'),
    'music.youtube.com': ('YouTube Music', r'/watch'),
    'www.deezer.com': ('Deezer', r'/(?:[a-z]{2}/)?track/\d+'),
    'listen.tidal.com': ('Tidal', r'/track/\d+'),
    'www.pandora.com': ('Pandora', r'/TR:\d+'),
    'play.napster.com': ('Napster', r'/track/tra\.\d+'),
    'www.boomplay.com': ('Boomplay', r'/songs/\d+'),
    'play.anghami.com': ('Anghami', r'/song/\d+'),
}


def track_id(url):
    if uri := TRACK_URI.fullmatch(url):
        return uri[1]
    parsed = urlsplit(url)
    match = TRACK_PATH.fullmatch(parsed.path) if parsed.netloc.lower() == 'open.spotify.com' else None
    if not match:
        raise ValueError('Для links нужна полная ссылка open.spotify.com/track/… или spotify:track:ID')
    return match[1]


class _ReleasePage(HTMLParser):
    def __init__(self, identifier):
        super().__init__()
        self.identifier = identifier
        self.matched = False
        self.links = {}

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        url = dict(attrs).get('href') or ''
        if not url.startswith('https://') or '\\' in url or any(c.isspace() or not c.isprintable() for c in url):
            return
        try:
            parsed = urlsplit(url)
        except ValueError:
            return
        if parsed.netloc == 'open.spotify.com' and parsed.path.rstrip('/') == '/track/' + self.identifier:
            self.matched = True
        if parsed.netloc in PLATFORMS:
            name, pattern = PLATFORMS[parsed.netloc]
            if re.fullmatch(pattern, parsed.path.rstrip('/')):
                self.links.setdefault(name, url)


def find_links(url, route, user_agent):
    identifier = track_id(url)

    def lookup(catalog):
        # Отправляем только ID. Параметры ссылки для обмена и cookies не передаются.
        options = {**route.curl_options, CurlOpt.MAXFILESIZE_LARGE: 2 * 1024 * 1024}
        try:
            with requests.Session(interface=route.source_address, curl_options=options, trust_env=False,
                                  headers={'User-Agent': user_agent, 'Accept': 'text/html'}) as session:
                response = session.get(catalog + identifier, timeout=10, allow_redirects=False)
                if response.status_code != 200:
                    return None
                page = _ReleasePage(identifier)
                page.feed(response.text)
                page.close()
                return page.links if page.matched else None
        except (requests.RequestsError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        pages = list(pool.map(lookup, CATALOGS))
    if all(page is None for page in pages):
        raise ValueError('Не удалось подтвердить ID трека в каталогах Songlink и artist.tools. '
                         'Проверьте ссылку и доступ к каталогам')
    result = {}
    for page in pages:
        for name, link in (page or {}).items():
            result.setdefault(name, link)
    if not result:
        raise ValueError('Для этого трека в доступных каталогах не найдено других площадок')
    return result

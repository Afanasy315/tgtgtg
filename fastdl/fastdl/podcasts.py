"""Загрузка разговорного выпуска из открытой RSS-ленты, которую указал пользователь."""

import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from yt_dlp.networking.exceptions import RequestError
from yt_dlp.utils import DownloadError

from .client import Download, Format, Formats
from .media import downloader

TYPES = {'audio/mpeg': 'mp3', 'audio/mp4': 'm4a', 'audio/x-m4a': 'm4a', 'audio/aac': 'aac',
         'audio/ogg': 'ogg', 'audio/opus': 'opus', 'audio/wav': 'wav', 'audio/flac': 'flac'}
EPISODES = {
    'Spotify': r'/(?:intl-[a-z]+/)?episode/[0-9A-Za-z]{22}/?',
    'Яндекс Музыка': r'/album/\d+/track/\d+/?',
    'VK Музыка': r'/podcast-?\d+_\d+/?',
}
LIMIT = 8 * 1024 * 1024


def public_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or '\\' in url or any(c.isspace() or not c.isprintable() for c in url)
            or parsed.port not in (443, None) or not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', parsed.hostname)):
        raise ValueError('Для ленты и файла выпуска нужны адреса HTTPS без логина и пароля')
    return url


def episode_name(site, url, title):
    if site not in EPISODES or not re.fullmatch(EPISODES[site], urlsplit(url).path):
        raise ValueError('Нужна ссылка на отдельный выпуск подкаста')
    if site == 'Яндекс Музыка':
        if not re.search(r'подкаст|эпизод|выпуск', title, re.I):
            raise ValueError('Страница Яндекс Музыки не распознана как выпуск подкаста')
        title = re.split(r'\s+(?:[—–-] )?слушать (?:бесплатно )?(?:онлайн )?(?:подкаст|выпуск|эпизод)', title, flags=re.I)[0]
    if site == 'VK Музыка':
        title = re.sub(r'\s+\|\s+(ВКонтакте|VK)$', '', title)
    return ' '.join(title.split())


def enclosure(xml, title):
    if len(xml) > LIMIT or b'<!ENTITY' in xml.upper():
        raise ValueError('Недопустимый размер или содержимое RSS')
    try:
        channel = ElementTree.fromstring(xml).find('channel')
    except ElementTree.ParseError as exc:
        raise ValueError('Не удалось прочитать RSS') from exc
    if channel is None:
        raise ValueError('Не найден канал RSS')
    matching = [item for item in channel.findall('item')
                if ' '.join(item.findtext('title', '').split()).casefold() == title.casefold()]
    if not title or len(matching) != 1:
        raise ValueError('В ленте нет единственного выпуска с точно таким названием')
    files = [e for e in matching[0].findall('enclosure') if e.get('type') in TYPES]
    if len(files) != 1:
        raise ValueError('Нужен один открытый аудиофайл в RSS выпуска')
    entry = files[0]
    return public_url(entry.get('url', '')), TYPES[entry.get('type')]


def fetch_episode(title, args, route):
    feed = public_url(args.rss)
    with downloader(route, args.fragments, args.output, progress_hook=getattr(args, 'progress_hook', None)) as dl:
        try:
            with dl.urlopen(feed) as response:
                url, ext = enclosure(response.read(LIMIT + 1), title)
            if args.command == 'formats':
                return Formats(title, (Format(ext, 'RSS автора'),))
            episode_id = hashlib.sha256(f'{feed}\n{title}'.encode()).hexdigest()[:16]
            info = dl.process_ie_result({
                'id': episode_id, 'title': title, 'url': url, 'ext': ext, 'vcodec': 'none',
                'extractor': 'podcast', 'extractor_key': 'RSS', 'webpage_url': feed,
            }, download=True)
        except (RequestError, DownloadError) as exc:
            raise ValueError('Не удалось получить ленту или аудиофайл издателя') from exc
        saved = (info.get('requested_downloads') or [info])[0].get('filepath')
        if not saved or not Path(saved).is_file() or not Path(saved).stat().st_size:
            raise ValueError('Не удалось подтвердить сохранение выпуска')
        return Download(Path(saved).absolute(), cached=dl.first_download is None)

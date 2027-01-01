"""Выбор сети для одного сервиса без изменения глобальных настроек процесса."""

import os
import re
import socket
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi import CurlOpt


class FastDLError(ValueError):
    """Ошибка конфигурации, доступа к сервису или сохранения записи."""


SERVICES = {
    'VK': 'vk', 'Пост VK': 'vk_video', 'VK Видео': 'vk_video', 'VK Музыка': 'vk_music',
    'Яндекс Музыка': 'yandex_music', 'YouTube': 'youtube', 'RuTube': 'rutube',
    'SoundCloud': 'soundcloud', 'Spotify': 'spotify', 'RSS': 'rss',
}
RU = {'VK', 'Пост VK', 'VK Видео', 'VK Музыка', 'Яндекс Музыка'}
KEYS = {'default', 'ru', 'other', *SERVICES.values()}


@dataclass(frozen=True)
class Route:
    device: str | None = None
    proxy: str | None = field(default=None, repr=False)

    @classmethod
    def parse(cls, value, key):
        if value == 'system':
            return cls()
        if isinstance(value, str) and re.fullmatch(r'interface:[a-zA-Z0-9_.:-]{1,15}', value):
            return cls(device=value.split(':', 1)[1])
        if isinstance(value, str) and all(c.isprintable() and not c.isspace() and c != '\\' for c in value):
            try:
                p = urlsplit(value)
                if (p.scheme in ('http', 'https', 'socks5', 'socks5h') and p.hostname and p.port
                        and p.path in ('', '/') and not p.query and not p.fragment):
                    # yt-dlp использует удалённый DNS для обеих записей SOCKS5.
                    scheme = 'socks5h' if p.scheme == 'socks5' else p.scheme
                    return cls(proxy=f'{scheme}://{p.netloc}')
            except ValueError:
                pass
        raise FastDLError(f'Проверьте маршрут {key}. Нужен system, interface:имя или URL прокси с портом')

    def verify(self):
        if self.device:
            if not sys.platform.startswith('linux'):
                raise FastDLError('Выбор интерфейса поддерживается в Linux. Используйте system или прокси')
            try:
                socket.if_nametoindex(self.device)
            except OSError:
                raise FastDLError(f'Нет интерфейса {self.device}. Проверьте настройки маршрута') from None
        return self

    @property
    def source_address(self):
        return 'if!' + self.device if self.device else None

    @property
    def label(self):
        if self.proxy:
            p = urlsplit(self.proxy)
            return f'{p.scheme}://{p.netloc.rsplit("@", 1)[-1]}'
        return f'interface:{self.device}' if self.device else 'system'

    @property
    def curl_options(self):
        # Не позволяем переменным *_PROXY и NO_PROXY изменить выбранный маршрут.
        return {CurlOpt.PROXY: (self.proxy or '').encode(), CurlOpt.NOPROXY: b''}


def load_routes(routes=None, config=None):
    """Настройки читаются при создании FastDL. Словарь routes изолирует клиента от настроек машины."""
    if routes is not None and config is not None:
        raise FastDLError('Укажите либо routes, либо config')
    if routes is None:
        routes = {}
        filename = config if config is not None else os.getenv('FASTDL_CONFIG')
        if filename is not None:
            try:
                with Path(filename).expanduser().open('rb') as stream:
                    data = tomllib.load(stream)
            except (OSError, ValueError, RuntimeError):
                raise FastDLError('Не удалось прочитать конфигурацию FastDL в формате TOML') from None
            if set(data) != {'routes'} or not isinstance(data['routes'], dict):
                raise FastDLError('В конфигурации нужна таблица [routes]')
            routes = data['routes']
        for old, key in [('FASTDL_DIRECT', 'ru'), ('FASTDL_VPN', 'other')]:
            if old in os.environ:
                routes[key] = 'interface:' + os.environ[old]
        for key in KEYS:
            name = f'FASTDL_{key.upper()}'
            if name in os.environ:
                routes[key] = os.environ[name]
    if not isinstance(routes, dict) or set(routes) - KEYS:
        raise FastDLError('Неизвестный ключ маршрута. Допустимы ' + ', '.join(sorted(KEYS)))
    return {key: Route.parse(value, key) for key, value in routes.items()}


def select(routes, site):
    # Сначала правило сайта, затем группы, затем общее правило. Это порядок выбора
    # до запроса. Если выбранный прокси недоступен, повторять запрос напрямую нельзя.
    key = SERVICES[site]
    group = 'ru' if site in RU else 'other'
    return (routes.get(key) or routes.get(group) or routes.get('default') or Route()).verify()

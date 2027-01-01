"""Одна обновляемая строка в stderr. В скриптах и логах остаётся только итог CLI."""

import os
import sys
from threading import Lock
from time import monotonic


def format_size(value):
    for unit in ('Б', 'КБ', 'МБ', 'ГБ', 'ТБ'):
        if value < 1000 or unit == 'ТБ':
            number = f'{value:.1f}'.removesuffix('.0') if value < 100 else f'{value:.0f}'
            return f'{number} {unit}'.replace('.', ',')
        value /= 1000


def _duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f'{hours}:' if hours else '') + f'{minutes:02d}:{seconds:02d}'


def _line(state, width):
    done = state.get('downloaded_bytes') or 0
    total = state.get('total_bytes')
    estimate = state.get('total_bytes_estimate')
    if state['status'] == 'finished':
        # Событие относится к потоку. Ещё может понадобиться сборка в FFmpeg.
        return f'100% · {format_size(total or done)} · Обработка…'[:width]

    index, count = state.get('fragment_index'), state.get('fragment_count')
    speed, eta = state.get('speed'), state.get('eta')
    # В HLS оценка размера меняется на каждом фрагменте, а их количество известно.
    if count and index is not None:
        ratio = index / count
    elif total or estimate:
        ratio = done / (total or estimate)
    else:
        ratio = None

    parts = [format_size(done)]
    if total:
        parts[0] += f' / {format_size(total)}'
    elif estimate and estimate >= done:
        parts[0] += f' / ~{format_size(estimate)}'
    if speed and speed > 0:
        parts.append(f'{format_size(speed)}/с')
    if eta is not None and eta >= 0:
        parts.append(f'осталось {_duration(eta)}')
    if count and index is not None:
        parts.append(f'фр. {index}/{count}')

    prefix = 'Загрузка' if ratio is None else f'{min(99, int(ratio * 100)):3}%'
    available = width - len(prefix) - 2
    if len(' · '.join(parts)) > available:
        parts[0] = format_size(done)
        while len(parts) > 1 and len(' · '.join(parts)) > available:
            parts.pop()
    details = ' · '.join(parts)
    cells = min(20, available - len(details) - 3)
    if ratio is not None and cells >= 8:
        filled = min(cells, int(cells * ratio))
        prefix += ' [' + '█' * filled + '░' * (cells - filled) + ']'
    return f'{prefix}  {details}'[:width]


class TerminalProgress:
    """Контекст возвращает обработчик yt-dlp или None при перенаправлении stderr."""

    def __init__(self, enabled=True):
        self.stream = sys.stderr if enabled and sys.stderr and sys.stderr.isatty() else None
        self._lock = Lock()
        self._next_update = 0
        self._previous_width = 0

    def __enter__(self):
        if self.stream:
            self._draw('Получаю данные…')
            return self

    def __exit__(self, *exc):
        with self._lock:
            if self.stream:
                self._draw('')
                self.stream = None

    def __call__(self, state):
        status = state.get('status')
        if status not in ('downloading', 'finished', 'error'):
            return
        with self._lock:
            if not self.stream:
                return
            now = monotonic()
            if status == 'downloading' and now < self._next_update:
                return
            self._next_update = now + 0.2 if status == 'downloading' else 0
            self._draw('' if status == 'error' else state.copy())

    def _draw(self, value):
        try:
            width = max(1, (os.get_terminal_size(self.stream.fileno()).columns or 80) - 1)
        except (OSError, ValueError):
            width = 79
        text = value[:width] if isinstance(value, str) else _line(value, width)
        try:
            self.stream.write('\r' + text.ljust(min(width, self._previous_width)) + ('' if text else '\r'))
            self.stream.flush()
            self._previous_width = len(text)
        except (OSError, ValueError):
            # Закрытый терминал или неподдерживаемая кодировка не должны сорвать загрузку.
            self.stream = None

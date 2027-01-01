"""FastDL загружает записи через сеть компьютера или уже доступный прокси.

Начните с fastdl/example.py. Команда python -m fastdl.example покажет
выбранные маршруты без подключения к сайтам. Справка в Python — help(FastDL).
"""

from .client import Download, FastDL, Format, Formats
from .routing import FastDLError

__all__ = ['Download', 'FastDL', 'FastDLError', 'Format', 'Formats']

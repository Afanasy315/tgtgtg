"""Однократный локальный вход для тех, у кого ещё нет файла сессии."""

import asyncio
import os

from telethon import TelegramClient

from .config import session_settings


async def login():
    api_id, api_hash, path, session_string = session_settings()
    if session_string:
        raise ValueError("SESSION_STRING уже задана. Для запуска используйте python -m giftbot.")
    path.parent.mkdir(parents=True, exist_ok=True)
    async with TelegramClient(str(path), api_id, api_hash) as client:
        if (await client.get_me()).bot:
            raise ValueError("Для отправки подарков нужен аккаунт пользователя.")
    print(f"Сессия сохранена в {path}. Не передавайте этот файл другим людям.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        asyncio.run(login())
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

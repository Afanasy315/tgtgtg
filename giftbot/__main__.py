import asyncio
import logging
import os

from aiogram import Bot
from aiogram.types import BotCommand
from aiogram.utils.token import TokenValidationError
from telethon import TelegramClient
from telethon.sessions import StringSession

from .bot import GiftBot
from .config import DATA, Settings, session_settings
from .gifts import Sender
from .payments import Payments


async def main():
    api_id, api_hash, path, session_string = session_settings()
    settings = Settings.load()
    if not session_string and not path.is_file():
        raise ValueError("Не найдена сессия. Укажите SESSION_PATH или выполните python -m giftbot.login.")
    try:
        session = StringSession(session_string) if session_string else str(path)
    except Exception as exc:
        raise ValueError("Проверьте SESSION_STRING. Нужна строка Telethon StringSession.") from exc
    client = TelegramClient(session, api_id, api_hash, receive_updates=False,
                            request_retries=0, flood_sleep_threshold=0, raise_last_call_error=True)
    DATA.mkdir(exist_ok=True)
    try:
        async with Bot(token=os.getenv("BOT_TOKEN", "").strip()) as bot:
            await client.connect()
            sender = Sender(client, settings)
            await sender.initialize()
            payments = Payments(DATA / "orders.sqlite3", sender)
            try:
                await bot.set_my_commands([
                    BotCommand(command="start", description="Выбрать получателя"),
                    BotCommand(command="cancel", description="Отменить выбор"),
                    BotCommand(command="id", description="Мой Telegram ID"),
                    BotCommand(command="paysupport", description="Помощь с оплатой"),
                ])
                dp = GiftBot(sender, payments).dispatcher()
                if not settings.payments and not settings.allowed:
                    print("Отправка закрыта. Узнайте свой /id и добавьте его в ALLOWED_USER_IDS.",
                          flush=True)
                elif settings.payments:
                    access = "по списку ID" if settings.allowed else "для всех"
                    print(f"Включена оплата в Telegram Stars. Доступ {access}.", flush=True)
                else:
                    print("Без счетов. Подарки оплачивает аккаунт отправителя.", flush=True)
                await dp.start_polling(bot, close_bot_session=False)
            finally:
                payments.db.close()
    finally:
        await client.disconnect()


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(main())
    except TokenValidationError:
        raise SystemExit("Проверьте BOT_TOKEN в .env.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

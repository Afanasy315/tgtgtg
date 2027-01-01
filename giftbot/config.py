import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def flag(name: str, default: bool) -> bool:
    value = os.getenv(name, str(default)).strip().lower()
    if value not in ("true", "false"):
        raise ValueError(f"{name} должен быть true или false.")
    return value == "true"


def session_settings() -> tuple[int, str, Path, str]:
    load_dotenv(ROOT / ".env", interpolate=False)
    api_id, api_hash = os.getenv("API_ID", "").strip(), os.getenv("API_HASH", "").strip()
    if not api_id.isdecimal() or not int(api_id) or not api_hash:
        raise ValueError("Заполните API_ID и API_HASH в .env.")
    path = ROOT / Path(os.getenv("SESSION_PATH") or "data/sender.session").expanduser()
    session_string = os.getenv("SESSION_STRING", "").strip()
    if not session_string and path.suffix != ".session":
        raise ValueError("SESSION_PATH должен указывать на файл .session Telethon.")
    return int(api_id), api_hash, path, session_string


@dataclass(frozen=True)
class Settings:
    allowed: frozenset[int]
    block_premium: bool = True
    payments: bool = False
    markup: int = 30
    support: str = ""

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env", interpolate=False)
        ids = [s.strip() for s in os.getenv("ALLOWED_USER_IDS", "").split(",") if s.strip()]
        if any(not s.isdecimal() or int(s) <= 0 for s in ids):
            raise ValueError("В ALLOWED_USER_IDS нужны числовые ID через запятую.")
        payments = flag("PAYMENTS_ENABLED", False)
        markup = os.getenv("MARKUP_PERCENT", "30").strip()
        if not markup.isdecimal():
            raise ValueError("MARKUP_PERCENT должен быть целым неотрицательным числом.")
        support = os.getenv("SUPPORT_USERNAME", "").strip()
        if payments and not re.fullmatch(r"@[a-zA-Z][a-zA-Z0-9_]{0,31}", support):
            raise ValueError("Для /paysupport укажите SUPPORT_USERNAME в формате @username.")
        return cls(frozenset(map(int, ids)), flag("BLOCK_PREMIUM", True),
                   payments, int(markup), support)

    def permits(self, user_id: int) -> bool:
        return user_id in self.allowed or (self.payments and not self.allowed)

    def total(self, stars: int, message_price: int) -> int:
        if not self.payments:
            return 0
        return (stars * (100 + self.markup) + 99) // 100 + 2 * message_price

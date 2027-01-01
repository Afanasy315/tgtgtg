import asyncio
import re
from dataclasses import dataclass

from telethon import TelegramClient, errors, functions, types, utils

from .config import Settings


class Problem(Exception):
    """Безопасное для показа пользователю объяснение отказа."""


class DeliveryUnknown(Exception):
    """Запрос на списание ушёл, но однозначного результата нет."""


@dataclass(frozen=True)
class Recipient:
    id: int
    username: str
    message_price: int
    unlimited: bool = True
    limited: bool = True

    @property
    def fee(self) -> int:
        return 2 * self.message_price


@dataclass(frozen=True)
class Gift:
    id: int
    emoji: str
    stars: int
    limited: bool = False


@dataclass(frozen=True)
class Order:
    buyer: int
    recipient: Recipient
    gift: Gift
    comment: str
    total: int


def username(text: str) -> str:
    match = re.fullmatch(
        r"(?:@|(?:https?://)?t\.me/)?([a-z][a-z0-9_]{0,31})/?",
        text.strip(), flags=re.I | re.ASCII,
    )
    if not match:
        raise Problem("Пришлите ник человека, например @username или t.me/username.")
    return match[1]


def gift_emoji(gift: types.StarGift) -> str:
    for attr in getattr(gift.sticker, "attributes", ()):
        if isinstance(attr, (types.DocumentAttributeSticker, types.DocumentAttributeCustomEmoji)):
            if attr.alt.strip():
                return attr.alt.strip()
    return f"🎁 {gift.title}" if gift.title else "🎁"


def describe_error(exc: Exception) -> str:
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, (errors.UsernameInvalidError, errors.UsernameNotOccupiedError)):
        return "Ник не найден. Проверьте написание и попробуйте ещё раз."
    if isinstance(exc, errors.FloodWaitError):
        return f"Telegram просит подождать {exc.seconds} с. Попробуйте позже."
    return {
        "BALANCE_TOO_LOW": "На аккаунте отправителя не хватает звёзд.",
        "USER_DISALLOWED_STARGIFTS": "Получатель запретил такие подарки.",
        "STARGIFT_USAGE_LIMITED": "Этот подарок уже раскупили.",
        "STARGIFT_MESSAGE_INVALID": "Telegram не принял комментарий к подарку.",
        "STARS_FORM_AMOUNT_MISMATCH": "Цена изменилась. Выберите подарок заново.",
        "API_GIFT_RESTRICTED_UPDATE_APP": "Telegram ограничил отправку через это приложение.",
    }.get(getattr(exc, "message", ""), "Не удалось выполнить запрос к Telegram. Попробуйте позже.")


class Sender:
    def __init__(self, client: TelegramClient, settings: Settings):
        self.client = client
        self.settings = settings
        self.premium = False
        self.comment_limit = 128

    async def initialize(self):
        me = await self.client.get_me()
        if not me or me.bot:
            raise ValueError("Нужна авторизованная сессия пользователя Telegram.")
        self.premium = bool(me.premium)
        config = await self.client(functions.help.GetAppConfigRequest(hash=0))
        values = {item.key: item.value for item in config.config.value}
        if values.get("stargifts_blocked", types.JsonBool(False)).value:
            raise ValueError("Telegram отключил подарки для этого приложения.")
        if "stargifts_message_length_max" in values:
            self.comment_limit = int(values["stargifts_message_length_max"].value)

    async def _resolve(self, name: str) -> tuple[Recipient, types.InputPeerUser]:
        result = await self.client(functions.contacts.ResolveUsernameRequest(username=name))
        if not isinstance(result.peer, types.PeerUser):
            raise Problem("Это канал или группа. Нужен ник человека.")
        user = next((u for u in result.users if u.id == result.peer.user_id), None)
        if not isinstance(user, types.User) or user.deleted or user.bot or user.is_self:
            raise Problem("Этому аккаунту нельзя отправить подарок. Выберите другого человека.")
        if self.settings.block_premium and user.premium:
            raise Problem(f"У @{name} есть Telegram Premium. Пока такому получателю "
                          "нельзя отправить подарок. Пришлите другой ник.")
        info = await self.client(functions.users.GetFullUserRequest(utils.get_input_user(user)))
        full = info.full_user
        blocked = full.disallowed_gifts or types.DisallowedGiftsSettings()
        # В userFull учитываются исключения именно для нашего отправителя.
        recipient = Recipient(user.id, name, full.send_paid_messages_stars or 0,
                              not blocked.disallow_unlimited_stargifts,
                              not blocked.disallow_limited_stargifts)
        if not recipient.unlimited and not recipient.limited:
            raise Problem(f"@{name} запретил получение обычных подарков. Пришлите другой ник.")
        return recipient, utils.get_input_peer(user)

    async def lookup(self, text: str) -> Recipient:
        recipient, _ = await self._resolve(username(text))
        return recipient

    async def catalog(self, recipient: Recipient) -> list[Gift]:
        result = await self.client(functions.payments.GetStarGiftsRequest(hash=0))
        gifts = []
        for gift in result.gifts:
            if not isinstance(gift, types.StarGift) or gift.sold_out or gift.auction or gift.stars <= 0:
                continue
            if gift.require_premium and not self.premium:
                continue
            if gift.limited and (not recipient.limited or (gift.availability_remains or 0) <= 0):
                continue
            if not gift.limited and not recipient.unlimited:
                continue
            if gift.limited_per_user and (gift.per_user_remains or 0) <= 0:
                continue
            if gift.locked_until_date:
                check = await self.client(functions.payments.CheckCanSendGiftRequest(gift.id))
                if not isinstance(check, types.payments.CheckCanSendGiftResultOk):
                    continue
            gifts.append(Gift(gift.id, gift_emoji(gift), gift.stars, bool(gift.limited)))
        if not gifts:
            raise Problem("Сейчас для этого получателя нет доступных обычных подарков.")
        return sorted(gifts, key=lambda g: g.stars)

    async def prepare(self, order: Order) -> functions.payments.SendStarsFormRequest:
        recipient, peer = await self._resolve(order.recipient.username)
        if recipient.id != order.recipient.id:
            raise Problem("Ник теперь принадлежит другому аккаунту. Проверьте получателя.")
        if recipient.message_price != order.recipient.message_price:
            raise Problem("Стоимость сообщения изменилась. Выберите получателя заново.")
        if not (recipient.limited if order.gift.limited else recipient.unlimited):
            raise Problem("Получатель отключил такие подарки.")
        if len(order.comment) > self.comment_limit:
            raise Problem("Комментарий слишком длинный.")
        invoice = types.InputInvoiceStarGift(
            peer=peer, gift_id=order.gift.id, hide_name=True, include_upgrade=False,
            message=types.TextWithEntities(order.comment, []) if order.comment else None,
        )
        form = await self.client(functions.payments.GetPaymentFormRequest(invoice))
        if (not isinstance(form, types.payments.PaymentFormStarGift)
                or form.invoice.currency != "XTR"
                or sum(p.amount for p in form.invoice.prices) != order.gift.stars):
            raise Problem("Telegram предложил другую цену. Выберите подарок заново.")
        return functions.payments.SendStarsFormRequest(form.form_id, invoice)

    async def check_balance(self, stars: int):
        status = await self.client(functions.payments.GetStarsStatusRequest(types.InputPeerSelf()))
        if status.balance.amount < stars:
            raise Problem("На аккаунте отправителя не хватает звёзд. Попробуйте позже.")

    async def send(self, order: Order):
        request = await asyncio.wait_for(self.prepare(order), timeout=25)
        # После этого вызова сетевой сбой уже не означает, что покупка не состоялась.
        try:
            result = await asyncio.wait_for(self.client(request), timeout=35)
        except errors.RPCError as exc:
            if exc.code in (400, 401, 403, 406, 420) and exc.message != "FORM_SUBMIT_DUPLICATE":
                raise Problem(describe_error(exc)) from exc
            raise DeliveryUnknown from exc
        except Exception as exc:
            raise DeliveryUnknown from exc
        if not isinstance(result, types.payments.PaymentResult):
            raise DeliveryUnknown

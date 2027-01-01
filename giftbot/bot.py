import logging
import secrets
from dataclasses import dataclass, field
from html import escape

from aiogram import Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .gifts import DeliveryUnknown, Gift, Order, Problem, Recipient, Sender, describe_error
from .payments import Payments

LOG = logging.getLogger(__name__)
PAGE_SIZE = 12
CHANGE = [("Изменить получателя", "new")]
Event = Message | CallbackQuery


@dataclass
class Draft:
    recipient: Recipient | None = None
    gifts: list[Gift] = field(default_factory=list)
    page: int = 0
    gift: Gift | None = None
    comment: str = ""


async def screen(event: Event, state: FSMContext, draft: Draft, text: str,
                 rows: list[list[tuple[str, str]]]):
    # Каждый экран получает свои кнопки. Старые и чужие подтверждения не сработают.
    key = secrets.token_hex(6)
    actions = {}
    keyboard = []
    for row in rows:
        buttons = []
        for label, action in row:
            data = f"{key}:{action}"
            actions[data] = action
            buttons.append(InlineKeyboardButton(text=label, callback_data=data))
        keyboard.append(buttons)
    await state.set_data({"draft": draft, "actions": actions})
    show = event.message.edit_text if isinstance(event, CallbackQuery) else event.answer
    await show(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
               parse_mode="HTML", disable_web_page_preview=True)


class GiftBot:
    def __init__(self, sender: Sender, payments: Payments):
        self.sender = sender
        self.cfg = sender.settings
        self.payments = payments

    def dispatcher(self) -> Dispatcher:
        dp = Dispatcher(events_isolation=SimpleEventIsolation())
        dp.message.register(self.message)
        dp.callback_query.register(self.button)
        dp.pre_checkout_query.register(self.payments.checkout)
        return dp

    async def start(self, event: Event, state: FSMContext):
        self.payments.cancel(event.from_user.id)
        price = (f"Наценка на подарок — {self.cfg.markup}%." if self.cfg.payments
                 else "Сейчас подарок оплачивает сервис. С вас <b>0 ⭐</b>.")
        await screen(event, state, Draft(), (
            "🎁 <b>Анонимные подарки</b>\n\n"
            "Получатель увидит аккаунт сервиса. Ваш профиль мы не передаём.\n\n"
            "Если у получателя платные сообщения, доплата составит двойную цену "
            f"одного сообщения. {price}\n\n"
            "<b>Кому подарим?</b>\nПришлите @username или ссылку t.me/username."
        ), [[("Что увидит получатель?", "privacy")]])

    async def message(self, message: Message, state: FSMContext):
        if message.chat.type != "private" or not message.from_user:
            return
        buyer = message.from_user.id
        if message.successful_payment:
            result = await self.payments.paid(message.bot, buyer, message.successful_payment)
            if result:
                await message.answer(result)
            return
        text = (message.text or "").strip()
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text else ""
        if command == "/paysupport":
            support = self.cfg.support or "администратору сервиса"
            await message.answer(f"По вопросам оплаты напишите {support}. Приложите чек или номер заказа.")
            return
        if command == "/id" or not self.cfg.permits(buyer):
            prefix = "" if self.cfg.permits(buyer) else "Доступ к боту ограничен. "
            await message.answer(f"{prefix}Ваш Telegram ID — {buyer}.")
            return
        if command == "/start":
            return await self.start(message, state)
        if command == "/cancel":
            await state.clear()
            self.payments.cancel(buyer)
            await message.answer("Выбор сброшен. Начать заново /start.")
            return
        if not text or text.startswith("/"):
            await message.answer("Пришлите обычный текст или начните заново /start.")
            return
        draft = (await state.get_data()).get("draft")
        if draft and draft.gift:
            if len(text) > self.sender.comment_limit:
                await message.answer(f"Сократите комментарий до {self.sender.comment_limit} символов. "
                                     f"Сейчас их {len(text)}.")
                return
            draft.comment = text
            return await self.review(message, state, draft)
        self.payments.cancel(buyer)
        try:
            recipient = await self.sender.lookup(text)
            draft = Draft(recipient)
            if not recipient.fee:
                draft.gifts = await self.sender.catalog(recipient)
        except Exception as exc:
            return await self.problem(message, state, exc)
        if recipient.fee:
            condition = (f"К цене подарка с наценкой {self.cfg.markup}% прибавим эту сумму."
                         if self.cfg.payments else "В бесплатном режиме с вас 0 ⭐, включая доплату.")
            await screen(message, state, draft, (
                f"<b>У @{recipient.username} платные сообщения</b>\n\n"
                f"Одно сообщение стоит {recipient.message_price} ⭐. Доплата сервиса — "
                f"2 × {recipient.message_price} = <b>{recipient.fee} ⭐</b>.\n\n"
                f"{condition}\n\nПродолжить на этих условиях?"
            ), [[("Да, выбрать подарок", "accept")], CHANGE])
            return
        await self.catalog(message, state, draft)

    async def catalog(self, event: Event, state: FSMContext, draft: Draft):
        draft.gift, draft.comment = None, ""
        who = draft.recipient
        start = draft.page * PAGE_SIZE
        buttons = []
        for index, gift in enumerate(draft.gifts[start:start + PAGE_SIZE], start):
            price = self.cfg.total(gift.stars, who.message_price) if self.cfg.payments else gift.stars
            buttons.append((f"{gift.emoji} — {price} ⭐", f"gift:{index}"))
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
        nav = []
        if draft.page:
            nav.append(("‹ Назад", f"page:{draft.page - 1}"))
        if start + PAGE_SIZE < len(draft.gifts):
            nav.append(("Дальше ›", f"page:{draft.page + 1}"))
        if nav:
            rows.append(nav)
        rows.append(CHANGE)
        hint = ("На кнопках указана итоговая цена с учётом всех доплат." if self.cfg.payments
                else "На кнопках указана цена в Telegram. С вас 0 ⭐.")
        await screen(event, state, draft,
                     f"🎁 <b>Выберите подарок для @{who.username}</b>\n\n{hint}\n"
                     "Затем можно будет добавить комментарий.", rows)

    async def review(self, event: Event, state: FSMContext, draft: Draft):
        who, gift = draft.recipient, draft.gift
        total = self.cfg.total(gift.stars, who.message_price)
        lines = [f"<b>Подарок для @{who.username}</b>", "", f"{escape(gift.emoji)} — {gift.stars} ⭐"]
        if self.cfg.payments:
            lines.append(f"Наценка {self.cfg.markup}% — {total - who.fee - gift.stars} ⭐")
            if who.fee:
                lines.append(f"Доплата за платные сообщения — {who.fee} ⭐")
        else:
            lines.append("Подарок и доплату оплачивает сервис." if who.fee
                         else "Подарок оплачивает сервис.")
        lines += [f"<b>С вас {total} ⭐</b>", ""]
        if draft.comment:
            lines.append(f"💬 <i>{escape(draft.comment)}</i>")
        else:
            lines.append("Можно добавить комментарий или оставить подарок без подписи.")
        submit = f"Получить счёт · {total} ⭐" if total else "Отправить подарок · 0 ⭐"
        edit = [("Изменить комментарий", "comment"), ("Убрать", "clear")] if draft.comment else [
            ("Добавить комментарий", "comment")]
        await screen(event, state, draft, "\n".join(lines),
                     [[(submit, "send")], edit, [("Другой подарок", "back")], CHANGE])

    async def button(self, query: CallbackQuery, state: FSMContext):
        data = await state.get_data()
        action = data.get("actions", {}).get(query.data)
        if (not action or not self.cfg.permits(query.from_user.id)
                or not isinstance(query.message, Message) or query.message.chat.id != query.from_user.id):
            return await query.answer("Кнопка устарела. Используйте последнее меню или /start.")
        await query.answer()
        draft = data["draft"]
        if action == "new":
            return await self.start(query, state)
        if action == "privacy":
            return await screen(query, state, Draft(), (
                "🔒 <b>Как работает анонимность</b>\n\n"
                "Подарок и комментарий придут от отдельного аккаунта сервиса. "
                "Получатель видит этот аккаунт и иногда страну его номера. "
                "На публичной странице подарка имя отправителя скрыто.\n\n"
                "Не указывайте личные данные в комментарии, если хотите сохранить анонимность.\n\n"
                "Пришлите @username получателя."
            ), [[("‹ Назад", "new")]])
        if action == "accept":
            try:
                draft.gifts = await self.sender.catalog(draft.recipient)
            except Exception as exc:
                return await self.problem(query, state, exc)
        if action.startswith("page:"):
            draft.page = int(action.split(":")[1])
        if action in ("accept", "back") or action.startswith("page:"):
            return await self.catalog(query, state, draft)
        if action.startswith("gift:"):
            draft.gift = draft.gifts[int(action.split(":")[1])]
        if action == "comment":
            return await screen(query, state, draft, (
                f"💬 <b>Комментарий к подарку для @{draft.recipient.username}</b>\n\n"
                f"Пришлите одно сообщение до {self.sender.comment_limit} символов. "
                "Получатель увидит текст вместе с подарком."
            ), [[("‹ К подарку", "review")], CHANGE])
        if action == "clear":
            draft.comment = ""
        if action == "send":
            return await self.submit(query, state, draft)
        await self.review(query, state, draft)

    async def submit(self, query: CallbackQuery, state: FSMContext, draft: Draft):
        who, gift = draft.recipient, draft.gift
        order = Order(query.from_user.id, who, gift, draft.comment,
                      self.cfg.total(gift.stars, who.message_price))
        await state.clear()
        if self.cfg.payments:
            await query.message.edit_text("Счёт действителен 15 минут. Для отмены нажмите /cancel.")
            try:
                await self.payments.invoice(query.bot, order)
            except TelegramAPIError as exc:
                self.payments.cancel(order.buyer)
                await self.problem(query, state, exc)
            return
        await query.message.edit_text("Отправляю подарок…")
        try:
            await self.sender.send(order)
        except DeliveryUnknown:
            LOG.error("Требуется проверка списания перед повторной отправкой.")
            await query.message.edit_text("Telegram не подтвердил доставку. Не повторяйте заказ, "
                                          "пока администратор не проверит списание.")
            return
        except Exception as exc:
            return await self.problem(query, state, exc)
        await screen(query, state, Draft(),
                     f"{escape(gift.emoji)} <b>Подарок отправлен!</b>\nПолучатель — @{who.username}.",
                     [[("Подарить ещё", "new")]])

    async def problem(self, event: Event, state: FSMContext, exc: Exception):
        if not isinstance(exc, Problem):
            LOG.warning("Запрос к Telegram не выполнен (%s)", type(exc).__name__)
        await screen(event, state, Draft(), escape(describe_error(exc)), [CHANGE])

import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from aiogram import Bot
from aiogram.methods import SendInvoice
from aiogram.types import Update
from telethon import functions as f, types as t

from giftbot.bot import GiftBot
from giftbot.config import Settings
from giftbot.gifts import Gift, Order, Problem, Sender, username
from giftbot.payments import Payments


def regular(gift_id=123, stars=15, emoji="🧸", **flags):
    attr = t.DocumentAttributeSticker(emoji, t.InputStickerSetEmpty())
    sticker = t.Document(1, 2, b"", None, "application/x-tgsticker", 1, 1, [attr])
    return t.StarGift(gift_id, sticker, stars, convert_stars=5, **flags)


class FakeClient:
    def __init__(self):
        self.user = t.User(100, username="alice", access_hash=101)
        self.full = t.UserFull(100, t.PeerSettings(), t.PeerNotifySettings(), 0)
        self.gifts = [regular(), regular(456, 25, "🌹")]
        self.price = 15
        self.balance = 100
        self.sent = []
        self.fail_send = False

    async def get_me(self):
        return t.User(99, is_self=True)

    async def __call__(self, request):
        bytes(request)  # Реальная сериализация запросов установленной версией Telethon.
        if isinstance(request, f.help.GetAppConfigRequest):
            config = t.JsonObjectValue("stargifts_message_length_max", t.JsonNumber(128))
            return t.help.AppConfig(1, t.JsonObject([config]))
        if isinstance(request, f.contacts.ResolveUsernameRequest):
            return t.contacts.ResolvedPeer(t.PeerUser(self.user.id), [], [self.user])
        if isinstance(request, f.users.GetFullUserRequest):
            return t.users.UserFull(self.full, [], [self.user])
        if isinstance(request, f.payments.GetStarGiftsRequest):
            return t.payments.StarGifts(1, self.gifts, [], [])
        if isinstance(request, f.payments.CheckCanSendGiftRequest):
            return t.payments.CheckCanSendGiftResultFail(t.TextWithEntities("locked", []))
        if isinstance(request, f.payments.GetPaymentFormRequest):
            return t.payments.PaymentFormStarGift(55, t.Invoice("XTR", [t.LabeledPrice("", self.price)]))
        if isinstance(request, f.payments.SendStarsFormRequest):
            self.sent.append(request)
            if self.fail_send:
                raise TimeoutError
            return t.payments.PaymentResult(t.Updates([], [], [], None, 1))
        if isinstance(request, f.payments.GetStarsStatusRequest):
            return t.payments.StarsStatus(t.StarsAmount(self.balance, 0), [], [])
        raise AssertionError(request)


class FakeBot(Bot):
    def __init__(self):
        super().__init__("12345:test")
        self.calls = []

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)
        return True


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "orders.sqlite3"
        self.client = FakeClient()
        self.bot = FakeBot()
        self.addAsyncCleanup(self.bot.session.close)
        self.addCleanup(lambda: self.payments.db.close())
        await self.launch()

    async def launch(self, paid=False):
        if hasattr(self, "payments"):
            self.payments.db.close()
        self.cfg = Settings(frozenset({42}), payments=paid, support="@support")
        self.sender = Sender(self.client, self.cfg)
        await self.sender.initialize()
        self.payments = Payments(self.path, self.sender)
        self.dp = GiftBot(self.sender, self.payments).dispatcher()

    async def feed(self, text=None, *, button=None, payer=42, checkout=None, success=None):
        user = {"id": payer, "first_name": "User", "is_bot": False}
        msg = {"message_id": 1, "date": 1710000000, "chat": {"id": payer, "type": "private"},
               "from": user, "text": text}
        if button:
            data = {"callback_query": {"id": "q", "from": user, "message": msg,
                                       "chat_instance": "x", "data": button}}
        elif checkout:
            data = {"pre_checkout_query": {"id": "pre", "from": user, **checkout}}
        else:
            if success:
                msg["successful_payment"] = success
            data = {"message": msg}
        update = Update.model_validate({"update_id": 1, **data}, context={"bot": self.bot})
        await self.dp.feed_update(self.bot, update)
        return self.bot.calls[-1]

    def key(self, label):
        for row in self.bot.calls[-1].reply_markup.inline_keyboard:
            for button in row:
                if label in button.text:
                    return button.callback_data
        self.fail(f"Не найдена кнопка {label}")

    async def click(self, label):
        return await self.feed(button=self.key(label))

    def test_inputs_and_price(self):
        self.assertEqual(username(" https://t.me/Alice_123/ "), "Alice_123")
        for bad in ["+79999999999", "t.me/user/post", "user name", "@bad<>", "https://evil.org/x"]:
            with self.assertRaises(Problem):
                username(bad)
        self.assertEqual(self.cfg.total(15, 3), 0)
        self.assertEqual(replace(self.cfg, payments=True).total(15, 3), 26)
        self.assertFalse(Settings(frozenset()).permits(42))
        self.assertTrue(Settings(frozenset(), payments=True).permits(42))

    @patch("giftbot.config.load_dotenv")
    def test_env_switches(self, _load_dotenv):
        with patch.dict(os.environ, {"ALLOWED_USER_IDS": "42, 51", "BLOCK_PREMIUM": "false",
                                     "PAYMENTS_ENABLED": "false"}, clear=True):
            cfg = Settings.load()
            self.assertFalse(cfg.block_premium)
            self.assertEqual(cfg.allowed, {42, 51})
            self.assertFalse(cfg.payments)
            os.environ["PAYMENTS_ENABLED"] = "typo"
            with self.assertRaises(ValueError):
                Settings.load()

    async def test_free_comment_and_replayed_button(self):
        self.assertIn("ограничен", (await self.feed("/start", payer=7)).text)
        self.assertIn("Кому подарим", (await self.feed("/start")).text)
        await self.feed("@alice")
        await self.click("🧸 — 15 ⭐")
        await self.click("Добавить комментарий")
        self.assertIn("Сократите", (await self.feed("x" * 129)).text)
        preview = await self.feed("Удачи <3 & ❤️")
        self.assertIn("&lt;3 &amp;", preview.text)
        send = self.key("Отправить подарок")
        await self.feed(button=send, payer=7)
        self.assertFalse(self.client.sent)
        self.assertIn("отправлен", (await self.feed(button=send)).text)
        await self.feed(button=send)
        self.assertEqual(len(self.client.sent), 1)
        invoice = self.client.sent[0].invoice
        self.assertTrue(invoice.hide_name)
        self.assertFalse(invoice.include_upgrade)
        self.assertEqual(invoice.message.text, "Удачи <3 & ❤️")
        self.assertEqual(invoice.peer.user_id, 100)
        self.assertFalse(any(isinstance(call, SendInvoice) for call in self.bot.calls))

    async def test_premium_and_fee(self):
        self.client.user.premium = True
        self.client.full.send_paid_messages_stars = 4
        self.assertIn("Telegram Premium", (await self.feed("alice")).text)
        self.sender.settings = replace(self.cfg, block_premium=False)
        self.assertIn("2 × 4", (await self.feed("alice")).text)
        consent = self.key("Да, выбрать")
        await self.click("Изменить получателя")
        self.assertIn("устарела", (await self.feed(button=consent)).text)
        await self.feed("alice")
        await self.click("Да, выбрать")
        await self.click("🧸")
        await self.click("Отправить подарок")
        self.assertIsNone(self.client.sent[0].invoice.message)

    async def test_pages_and_edit_comment(self):
        self.client.gifts = [regular(i, i) for i in range(1, 15)]
        await self.feed("alice")
        await self.click("Дальше")
        await self.click("🧸 — 13 ⭐")
        await self.feed("Первая версия")
        await self.click("Изменить комментарий")
        self.assertIn("Вторая версия", (await self.feed("Вторая версия")).text)
        self.assertNotIn("Вторая версия", (await self.click("Убрать")).text)
        await self.click("Другой подарок")
        await self.click("Назад")
        await self.click("🧸 — 7 ⭐")
        self.client.price = 7
        await self.click("Отправить подарок")
        self.assertEqual(self.client.sent[0].invoice.gift_id, 7)
        self.assertIsNone(self.client.sent[0].invoice.message)

    async def test_catalog_and_exemption(self):
        self.client.user.send_paid_messages_stars = 7
        self.client.full.send_paid_messages_stars = 0
        self.client.gifts += [
            regular(1, sold_out=True), regular(2, require_premium=True),
            regular(3, auction=True), regular(4, limited=True, availability_remains=0),
            regular(5, limited_per_user=True, per_user_remains=0),
            regular(6, locked_until_date=datetime.now(timezone.utc)),
            regular(7, limited=True, availability_remains=1), regular(8, stars=0),
            t.StarGiftUnique(9, 12, "Test", "test", 1, [], 1, 2),
        ]
        who = await self.sender.lookup("@alice")
        self.assertEqual(who.fee, 0)
        self.assertEqual([g.id for g in await self.sender.catalog(who)], [123, 7, 456])
        self.client.full.disallowed_gifts = t.DisallowedGiftsSettings(disallow_limited_stargifts=True)
        who = await self.sender.lookup("alice")
        self.assertEqual([g.id for g in await self.sender.catalog(who)], [123, 456])

    async def test_new_owner_new_fee_and_new_price(self):
        who = await self.sender.lookup("alice")
        order = Order(42, who, Gift(123, "🧸", 15), "", 0)
        self.client.user.id = 101
        with self.assertRaisesRegex(Problem, "другому аккаунту"):
            await self.sender.send(order)
        self.client.user.id = 100
        self.client.full.send_paid_messages_stars = 3
        with self.assertRaisesRegex(Problem, "изменил"):
            await self.sender.send(order)
        self.client.full.send_paid_messages_stars = 0
        self.client.price = 25
        with self.assertRaisesRegex(Problem, "цену"):
            await self.sender.send(order)
        self.assertFalse(self.client.sent)

    async def invoice(self):
        await self.launch(paid=True)
        self.client.full.send_paid_messages_stars = 3
        await self.feed("alice")
        await self.click("Да, выбрать")
        await self.click("🧸 — 26 ⭐")
        invoice = await self.click("Получить счёт")
        self.assertIsInstance(invoice, SendInvoice)
        self.assertEqual(invoice.prices[0].amount, 26)
        self.assertFalse(self.client.sent)
        return dict(currency=invoice.currency, total_amount=26, invoice_payload=invoice.payload)

    async def test_cancelled_or_expired_invoice(self):
        payment = await self.invoice()
        await self.feed("/cancel")
        self.assertFalse((await self.feed(checkout=payment)).ok)
        payment = await self.invoice()
        self.payments.db.execute("UPDATE orders SET created=0")
        self.assertFalse((await self.feed(checkout=payment)).ok)
        self.assertFalse(self.client.sent)

    async def test_no_free_access_after_switching_from_paid(self):
        payment = await self.invoice()
        await self.feed(checkout=payment)
        await self.launch(paid=False)
        receipt = payment | dict(telegram_payment_charge_id="switched", provider_payment_charge_id="")
        self.assertIn("возвращены", (await self.feed(success=receipt)).text)
        self.assertFalse(self.client.sent)

    async def test_invoice_checks_and_restart(self):
        payment = await self.invoice()
        self.assertFalse((await self.feed(checkout=payment, payer=7)).ok)
        for change in [dict(total_amount=1), dict(currency="EUR"), dict(invoice_payload="bad")]:
            self.assertFalse((await self.feed(checkout=payment | change)).ok)
        self.client.balance = 0
        self.assertFalse((await self.feed(checkout=payment)).ok)
        self.client.balance = 100
        self.assertTrue((await self.feed(checkout=payment)).ok)
        self.assertFalse((await self.feed(checkout=payment)).ok)
        self.assertFalse(self.client.sent)
        await self.launch(paid=True)
        receipt = payment | dict(telegram_payment_charge_id="abc", provider_payment_charge_id="")
        await self.feed(success=receipt)
        await self.feed(success=receipt)
        self.assertEqual(len(self.client.sent), 1)
        self.assertEqual(self.payments.db.execute("SELECT status, body FROM orders").fetchone(),
                         ("sent", None))

    async def test_refund_on_definite_failure(self):
        payment = await self.invoice()
        await self.feed(checkout=payment)
        self.client.price = 500
        receipt = payment | dict(telegram_payment_charge_id="badprice", provider_payment_charge_id="")
        self.assertIn("возвращены", (await self.feed(success=receipt)).text)
        self.assertFalse(self.client.sent)
        self.assertEqual(self.payments.db.execute("SELECT status FROM orders").fetchone()[0],
                         "refunded")

    async def test_timeout_does_not_retry(self):
        payment = await self.invoice()
        await self.feed(checkout=payment)
        self.client.fail_send = True
        receipt = payment | dict(telegram_payment_charge_id="pending", provider_payment_charge_id="")
        await self.feed(success=receipt)
        await self.feed(success=receipt)
        self.assertEqual(len(self.client.sent), 1)
        self.assertEqual(self.payments.db.execute("SELECT status FROM orders").fetchone()[0], "review")

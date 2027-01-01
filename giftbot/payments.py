import asyncio
import json
import logging
import secrets
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

from aiogram import Bot
from aiogram.types import LabeledPrice, PreCheckoutQuery, SuccessfulPayment

from .gifts import DeliveryUnknown, Gift, Order, Problem, Recipient, Sender, describe_error

LOG = logging.getLogger(__name__)
INVOICE_TTL = 15 * 60


class Payments:
    """Состояние счетов переживает перезапуск. Бесплатные заказы сюда не попадают."""

    def __init__(self, path: Path, sender: Sender):
        self.sender = sender
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                token TEXT PRIMARY KEY, buyer INTEGER NOT NULL, created INTEGER NOT NULL,
                body TEXT, status TEXT NOT NULL, charge TEXT UNIQUE
            )
        """)
        for token, status in self.db.execute(
            "SELECT token, status FROM orders WHERE status IN ('sending', 'review', 'refunding')"
        ):
            LOG.warning("Проверьте вручную заказ %s (%s)", token, status)

    def cancel(self, buyer: int):
        self.db.execute("DELETE FROM orders WHERE status='invoice' AND (buyer=? OR created<?)",
                        (buyer, int(time.time()) - INVOICE_TTL))

    async def invoice(self, bot: Bot, order: Order):
        self.cancel(order.buyer)
        token = "gift_" + secrets.token_hex(12)
        self.db.execute("INSERT INTO orders VALUES (?, ?, ?, ?, 'invoice', NULL)",
                        (token, order.buyer, int(time.time()), json.dumps(asdict(order))))
        await bot.send_invoice(
            chat_id=order.buyer, title=f"{order.gift.emoji} Подарок"[:32],
            description=f"Для @{order.recipient.username}. Наценка и доплата уже включены.",
            payload=token, currency="XTR", provider_token="", protect_content=True,
            prices=[LabeledPrice(label="Подарок с доставкой", amount=order.total)],
        )

    def _order(self, buyer: int, payment: PreCheckoutQuery | SuccessfulPayment,
               status: str) -> Order | None:
        row = self.db.execute("SELECT body, created FROM orders WHERE token=? AND buyer=? AND status=?",
                              (payment.invoice_payload, buyer, status)).fetchone()
        if not row or payment.currency != "XTR":
            return None
        if status == "invoice" and time.time() - row[1] > INVOICE_TTL:
            return None
        data = json.loads(row[0])
        if data["total"] != payment.total_amount or data["buyer"] != buyer:
            return None
        data["recipient"] = Recipient(**data["recipient"])
        data["gift"] = Gift(**data["gift"])
        return Order(**data)

    async def checkout(self, query: PreCheckoutQuery):
        buyer, cfg = query.from_user.id, self.sender.settings
        order = self._order(buyer, query, "invoice")
        if not (order and cfg.payments and cfg.permits(buyer)
                and cfg.total(order.gift.stars, order.recipient.message_price) == order.total):
            await query.answer(ok=False, error_message="Счёт недействителен. Начните заново /start.")
            return

        async def verify():
            await self.sender.prepare(order)
            await self.sender.check_balance(order.gift.stars)

        try:
            # Bot API ждёт ответ на pre_checkout_query не более 10 секунд.
            await asyncio.wait_for(verify(), timeout=6)
        except Exception as exc:
            await query.answer(ok=False, error_message=describe_error(exc))
            return
        changed = self.db.execute("UPDATE orders SET status='approved' WHERE token=? AND status='invoice'",
                                  (query.invoice_payload,)).rowcount
        await query.answer(ok=bool(changed), error_message=None if changed else "Счёт уже закрыт.")

    async def _refund(self, bot: Bot, token: str, buyer: int, charge: str) -> str:
        self.db.execute("UPDATE orders SET status='refunding' WHERE token=?", (token,))
        try:
            await bot.refund_star_payment(user_id=buyer, telegram_payment_charge_id=charge)
        except Exception as exc:
            LOG.error("Заказ %s требует ручного возврата (%s)", token, type(exc).__name__)
            return f"Нужен ручной возврат. Передайте номер {token} в /paysupport."
        self.db.execute("UPDATE orders SET status='refunded', body=NULL WHERE token=?", (token,))
        return "Звёзды возвращены. Начать заново /start."

    async def paid(self, bot: Bot, buyer: int, payment: SuccessfulPayment) -> str | None:
        token, charge = payment.invoice_payload, payment.telegram_payment_charge_id
        if not token.startswith("gift_") or payment.currency != "XTR":
            return None
        if self.db.execute("SELECT 1 FROM orders WHERE charge=?", (charge,)).fetchone():
            return None
        order = self._order(buyer, payment, "approved")
        if not order:
            # Второй платёж по тому же счёту нельзя превращать во второй подарок.
            token = secrets.token_hex(12)
            self.db.execute("INSERT INTO orders VALUES (?, ?, ?, NULL, 'refunding', ?)",
                            (token, buyer, int(time.time()), charge))
            return await self._refund(bot, token, buyer, charge)

        self.db.execute("UPDATE orders SET status='sending', charge=? WHERE token=?", (charge, token))
        try:
            if not self.sender.settings.payments or not self.sender.settings.permits(buyer):
                raise Problem("Оплата отключена.")
            await self.sender.send(order)
        except DeliveryUnknown:
            self.db.execute("UPDATE orders SET status='review' WHERE token=?", (token,))
            LOG.error("Проверьте списание по заказу %s", token)
            return f"Telegram не подтвердил доставку. Не повторяйте заказ. Код {token} для /paysupport."
        except Exception as exc:
            LOG.warning("Отказ до доставки %s (%s)", token, type(exc).__name__)
            return f"{describe_error(exc)} " + await self._refund(bot, token, buyer, charge)

        self.db.execute("UPDATE orders SET status='sent', body=NULL WHERE token=?", (token,))
        return f"Готово! {order.gift.emoji} отправлен получателю @{order.recipient.username}. Ещё один /start."

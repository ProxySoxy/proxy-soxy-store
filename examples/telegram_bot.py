"""Как добавить магазин в существующий бот на aiogram 3.

    import os
    from soxy_store.client import Client
    from examples.telegram_bot import router

    shop = Client(os.environ["SOXY_PUBLIC_URL"], os.environ["SOXY_STORE_TOKEN"])
    dp.include_router(router(shop, billing))

Подключите роутер до универсальных обработчиков. Используйте свой Dispatcher и
обычный способ приёма обновлений. Ключ Store API остаётся на сервере продавца.
Для кнопки Web App нужен публичный HTTPS-адрес виджета. Не журналируйте сообщения
целиком, аргументы Telegram API или ответы /sessions с временными ссылками.

billing реализует интерфейс ниже в вашей системе платежей. Для собственной кассы
передайте URL счёта через client.checkout(...) и вызывайте settle_verified()
из обработчика подтверждённого платежа. Сначала сверьте по API кассы успешное
зачисление, получателя, заказ, валюту и сумму со своей записью. Сохраняйте
проводку и задачу сверки до обращения в Store API. Не запускайте альтернативное
списание с баланса по заказу с уже созданным счётом.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Protocol
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.exceptions import AiogramError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from soxy_store.client import APIError, Client


class Billing(Protocol):
    async def debit_once(
        self,
        *,
        order_id: str,
        buyer_id: str,
        amount_minor: int,
        currency: str,
        expires_at: int,
    ) -> str | None:
        """Атомарно списать средства со счёта покупателя в вашем магазине.

        В одной транзакции проверьте срок, способ оплаты и остаток, запишите
        уникальную проводку для пары (магазин, order_id) и задачу на сверку.
        Повтор с тем же покупателем и суммой возвращает прежний ID проводки.
        Несовпадение или неопределённый результат требуют исключения и сверки.
        None означает подтверждённый отказ из-за нехватки средств.
        """
        ...


async def settle_verified(
    client: Client,
    *,
    order_id: str,
    buyer_id: str,
    amount_minor: int,
    currency: str,
    reference: str,
) -> dict:
    """Вызывается только сервером после подтверждения реальной проводки.

    При разрыве связи обработчик сохранённой задачи вызывает эту функцию
    с теми же данными, без повторного вызова debit_once. При review, отказе
    или истечении срока сверьте платёж до возврата. Завершайте задачу после
    подтверждённой выдачи либо обработки расхождения в своём учёте.
    """
    order = await asyncio.to_thread(client.order, order_id, buyer_id)
    if (
        type(amount_minor) is not int
        or amount_minor != order["amount_minor"]
        or currency != order["currency"]
        or not reference
    ):
        raise ValueError("Сверьте реквизиты платежа с заказом")
    # Передаём даже поздний платёж для сверки. Один и тот же reference позволяет
    # проверить проводку, если первый ответ потерялся, без повторного списания.
    result = await asyncio.to_thread(
        client.settle,
        order_id,
        buyer_id,
        reference=reference,
        amount_minor=amount_minor,
        currency=currency,
    )
    if order["state"] == result["state"] == "processing":
        return await asyncio.to_thread(client.recover, order_id, buyer_id)
    return result


def _personal(message: Message, user_id: int) -> bool:
    return message.chat.type == "private" and message.chat.id == user_id


def _buyer(user_id: int) -> str:
    return f"tg_{user_id}"


async def _show_orders(client: Client, message: Message, buyer_id: str) -> None:
    try:
        page = await asyncio.to_thread(client.orders, buyer_id, state="awaiting_payment")
    except APIError:
        await message.answer("Не удалось загрузить заказы. Повторите /proxy_pay через минуту.")
        return
    rows = []
    for order in page["items"]:
        if (
            order["state"] != "awaiting_payment"
            or order.get("checkout_url")
            or order["expires_at"] <= time.time()
        ):
            continue
        amount = order["amount_minor"]
        oid = order["id"]
        label = f"Оплатить №{oid[:8]} · {amount // 100},{amount % 100:02d} ₽"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"psx:pay:{oid}:{amount}")])
    if not rows:
        await message.answer("Нет заказов для оплаты с баланса. Открыть магазин — /proxy")
        return
    await message.answer(
        "При нажатии спишем указанную сумму с вашего баланса в магазине.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


async def _pay(client: Client, billing: Billing, *, order_id: str, buyer_id: str, displayed: int) -> str:
    # Не доверяем сумме и ID в callback. Сервер повторно сверяет владельца заказа.
    order = await asyncio.to_thread(client.order, order_id, buyer_id)
    if order["state"] == "issued":
        return "Заказ уже выдан. Откройте /proxy."
    if (
        order["state"] != "awaiting_payment"
        or order.get("checkout_url")
        or order["amount_minor"] != displayed
        or order["expires_at"] <= time.time()
    ):
        return "Заказ изменился или уже обрабатывается. Проверьте его в /proxy."
    request = {
        "order_id": order_id,
        "buyer_id": buyer_id,
        "amount_minor": order["amount_minor"],
        "currency": order["currency"],
    }
    account = await asyncio.to_thread(client.account)
    if not account.get("worker_ready") or account["balance_minor"] < order["wholesale_minor"]:
        return "Сейчас оплатить заказ не получится. Повторите позже."
    reference = await billing.debit_once(**request, expires_at=order["expires_at"])
    if reference is None:
        return "На балансе магазина недостаточно средств."
    result = await settle_verified(client, **request, reference=reference)
    if result["state"] == "issued":
        return "Готово! Прокси доступны в /proxy."
    if result["state"] == "processing":
        return "Оплата получена. Заказ обрабатывается. Проверить статус — /proxy"
    return "Платёж принят на сверку. Повторно оплачивать заказ не нужно."


def router(client: Client, billing: Billing) -> Router:
    """Добавляет /proxy, /proxy_pay и кнопки в личный чат вашего бота."""
    routes = Router(name="proxy_soxy_store")

    @routes.message(Command("proxy"), F.chat.type == "private")
    async def open_store(message: Message) -> None:
        user = message.from_user
        if not user or not _personal(message, user.id):
            return
        lang = "ru" if (user.language_code or "ru").startswith("ru") else "en"
        try:
            session = await asyncio.to_thread(client.session, _buyer(user.id), origin="", language=lang)
            url = urlsplit(session["url"])
            if (
                url.scheme != "https"
                or not url.hostname
                or "@" in url.netloc
                or url.query
                or not url.path.endswith("/widget/")
                or not url.fragment.startswith("token=")
                or session["expires_at"] <= time.time()
            ):
                raise ValueError("Требуется действующая HTTPS-ссылка на виджет")
            buttons = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Открыть магазин",
                            web_app=WebAppInfo(url=session["url"]),
                        )
                    ],
                    [InlineKeyboardButton(text="К оплате", callback_data="psx:orders")],
                ]
            )
            await message.answer(
                "Выберите услугу в магазине. Затем вернитесь в чат и нажмите "
                "«К оплате», чтобы увидеть сумму и подтвердить списание.",
                reply_markup=buttons,
                protect_content=True,
            )
            return
        except (AiogramError, APIError, ValueError, TypeError, KeyError, OSError):
            # Ошибка Telegram или валидации кнопки может содержать URL с токеном.
            failure = "Не удалось открыть магазин. Попробуйте /proxy чуть позже."
        await message.answer(failure)

    @routes.message(Command("proxy_pay"), F.chat.type == "private")
    async def pending(message: Message) -> None:
        if message.from_user and _personal(message, message.from_user.id):
            await _show_orders(client, message, _buyer(message.from_user.id))

    @routes.callback_query(F.data.startswith("psx:"))
    async def action(callback: CallbackQuery) -> None:
        await callback.answer()
        msg = callback.message
        if not isinstance(msg, Message) or not _personal(msg, callback.from_user.id):
            return
        buyer_id = _buyer(callback.from_user.id)
        if callback.data == "psx:orders":
            await _show_orders(client, msg, buyer_id)
            return
        match = re.fullmatch(r"psx:pay:([a-f0-9]{32}):([1-9][0-9]{0,18})", callback.data or "")
        if not match:
            return
        try:
            result = await _pay(
                client,
                billing,
                order_id=match[1],
                buyer_id=buyer_id,
                displayed=int(match[2]),
            )
        except Exception:  # noqa: BLE001 — сообщения об ошибках кассы могут содержать реквизиты
            # Не даём вторую команду на списание при неизвестном результате.
            result = "Не удалось подтвердить результат. Не платите повторно. Проверьте заказ в /proxy."
        await msg.answer(result)

    return routes

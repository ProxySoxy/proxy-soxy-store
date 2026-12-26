# Proxy Soxy Reseller

**Русский** · [English](README.md) · [Скачать v2.2.0](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v2.2.0) · [MIT](LICENSE)

Запустите магазин прокси под своим брендом или добавьте продажи в работающий сервис. Покупатель платит вам. Оптовая стоимость списывается с подтверждённого баланса Proxy Soxy. Цены для покупателей назначаете вы.

## Как вы хотите продавать?

| Задача | Что вы получите | Инструкция |
| --- | --- | --- |
| **Хочу запустить свой Telegram-магазин** | Готовый бот, размещённая витрина, 12 дизайнов, кабинет владельца, оплата и выдача | [Standalone](docs/STANDALONE.ru.md) · [client.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip) |
| **Хочу встроить продажи в свой проект** | Адаптивный виджет для сайта или бота. Ваша авторизация, пользователи, баланс и кассы | [Embed](docs/EMBED.ru.md) · [embed.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/embed.zip) |
| **Хочу использовать API и SDK** | Сервер заказов без витрины, REST для любого языка, Python SDK | [API и SDK](docs/API.ru.md) · [OpenAPI](soxy_store/openapi.yaml) · [Python](https://github.com/ProxySoxy/proxy-soxy-store/releases/download/v2.2.0/proxy_soxy_embed-2.2.0-py3-none-any.whl) |

<p align="center">
  <img src="docs/screens/catalog-ru.png" width="30%" alt="Покупка прокси с UDP">
  <img src="docs/screens/rotation-ru.png" width="30%" alt="Ротационные прокси">
  <img src="docs/screens/design-ru.png" width="30%" alt="Оформление магазина в кабинете">
</p>

## Готовый магазин

1. Создайте бота в [@BotFather](https://t.me/BotFather). Скачайте [client.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip) и [контрольную сумму](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/SHA256SUMS).
2. На хостинге выберите Python 3.12, распакуйте архив, установите зависимости из `requirements.txt` и запустите `python main.py`. Введите токен в закрытом поле.
3. Подтвердите владение по приватной ссылке из `.reseller/activate.txt`. В кабинете подключите [свой аккаунт Proxy Soxy](https://t.me/ProxySoxyBot/proxies?startapp=stores), укажите лимиты, настройте логотип, товары, цены и способы оплаты.

[Полная инструкция для владельца](docs/STANDALONE.ru.md) · [BHost и панели хостинга](docs/HOSTING.md#установка-в-панели) · [Скриншоты](docs/screens)

## Свой бот или сайт

<img src="docs/widget.png" align="right" width="218" alt="Встраиваемый виджет с выбором страны, срока и UDP">

Запустите сервис на собственном домене. Передавайте покупателю персональную ссылку на виджет, сохраняя свой обработчик Telegram или сайт. В вашем проекте остаются авторизация, собственные товары и касса. Для готового интерфейса используйте [виджет](docs/EMBED.ru.md). Для своей реализации выберите [режим без виджета](docs/API.ru.md).

- [Сайт на Flask](examples/website.py) · [Роутер aiogram 3](examples/telegram_bot.py)
- [Баланс покупателя](examples/wallet.py) · [Подключение кассы](examples/checkout.py)
- [Смешанный каталог](examples/catalog.py) · [Наценка, цена и бренд](docs/CUSTOMIZE.ru.md)
- [Python SDK](examples/sdk_order.py) · [Прямые HTTP-запросы](examples/http.sh)

Сервис магазина и обработчик заказов используют один журнал. Только доверенный сервер продавца подтверждает поступление денег. Обработчик сохраняет номер операции и повторяет запрос с прежним ключом после потери ответа.

<br clear="all">

## Что поддерживается

| Возможность | Standalone | Embed и API |
| --- | --- | --- |
| Статика HTTP и SOCKS5, продление, UDP | Да | Да |
| Ротационные прокси | Да, по каталогу | [Включаются отдельно](docs/API.ru.md#ротация) при наличии тарифов |
| Где работает витрина | На платформе Proxy Soxy | На вашем сервере или в вашем приложении |
| Оплата | Доступные способы в кабинете | Ваш баланс или касса через серверный адаптер |
| Собственный бот | Нужен | По желанию |

Для самостоятельной закупки через Embed и API нужен обычный ключ Proxy Soxy, счёт RU в рублях и согласие на расходы. Котировка действует ограниченное время и не резервирует товар. При поздней оплате или неопределённом результате нужна сверка. Реальный вызов подтверждения платежа может привести к закупке.

## Установка и обслуживание

Владелец управляет подписанными через Sigstore обновлениями Telegram-бота в разделе «Обновления». Для перехода с 1.x, 2.0.0 и 2.1.0 сохраните профиль и один раз замените код вручную.

[Docker Compose](docs/DOCKER.ru.md) · [Обновление и миграция](docs/MIGRATION.ru.md) · [Архитектура и расширения](docs/CUSTOMIZE.ru.md) · [Сообщество](https://t.me/ProxySoxyAPI)

Открытая часть распространяется по лицензии MIT. Вы можете менять код и оформление, использовать свой домен и размещать сервис самостоятельно. Сеть прокси, оптовое исполнение и размещённая платформа предоставляются Proxy Soxy.

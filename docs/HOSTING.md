# Proxy Soxy Reseller - Open Source Proxy Store

[English](../README.md) · [Русский](../README.ru.md) · [Инструкция на русском](#установка-в-панели)

## Hosting panel setup

Use the **Standalone** archive `client.zip` for BHost and other Python hosts. The hosted shop offers rotating plans from its live catalog. The self-hosted API setting `SOXY_ROTATION` does not apply here. A template needs just one secret field, `BOT_TOKEN`. The user chooses their own payment methods and confirms spending separately in the seller dashboard.

| Resource | URL |
| --- | --- |
| Source | https://github.com/ProxySoxy/proxy-soxy-store |
| Current stable release for this guide | [v2.2.0](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v2.2.0) |
| Pinned installer | https://github.com/ProxySoxy/proxy-soxy-store/releases/download/v2.2.0/client.zip |
| Pinned checksum | https://github.com/ProxySoxy/proxy-soxy-store/releases/download/v2.2.0/SHA256SUMS |
| Latest stable installer | https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip |
| Latest checksum | https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/SHA256SUMS |

Pin a release for reproducible deployments. Download the installer and checksum from the same tag over HTTPS, following GitHub redirects. Verify with `sha256sum -c SHA256SUMS` before extraction. A checksum mismatch must stop deployment. If the latest links cross a release change, resolve the new tag first and fetch both files again. Never save a temporary redirect URL as the template source.

### Runtime

- Use Python 3.12 with pip and venv. Extract `client.zip` into an empty private directory. The root contains `main.py`, `requirements.txt`, `src/`, `docs/`, the README files, license and `.env.example`. Set this root as the working directory. GitHub’s automatically generated source archive has a different layout.
- Install dependencies in a dedicated environment with `python -m pip install -r requirements.txt`. Install from a package index or use a compatible local wheel cache. The application uses no private package source.
- Run `python main.py` as a regular user. Keep **one active process per bot**. Allow long polling and outbound HTTPS on port 443 to `api.telegram.org` and `reseller.soxydata.com`. Users open the storefront at `app.psnode.me` and the dashboard at `reseller.soxydata.com`. No public port, webhook, domain or reverse proxy is required on the host.
- Keep a writable private `.reseller/` directory adjacent to `main.py`. Use persistent storage with exclusive file locks, atomic rename, sync and file ownership. Restrict it to a single installation and user. On Linux, use `0700` for the directory and `0600` for its files. The process needs a separate private writable directory for each store.
- Send `SIGTERM` and wait for the process to exit before replacing files or starting another instance. Let active requests finish. Use restart backoff on network failures and stop retrying on configuration errors (exit code 2).

### Fields and owner activation

| Field | Template behavior |
| --- | --- |
| `BOT_TOKEN` | Required secret. Mask input, keep the value out of URLs, logs, command arguments and analytics. |
| `INSTALL_SOURCE` | Optional, defaults to `self`. A host can preset `host:example` or `partner:example` using a public slug of 1–32 lowercase ASCII letters, digits, hyphens or underscores starting with a letter or digit. The existing `bhost` code also works. This records attribution only. |
| `OWNER_ID` | Leave empty for normal activation. If private file access is unavailable, the owner can [find their own ID](STANDALONE.md#find-your-telegram-id) and save it privately before registration. |

After first launch, let the authenticated installation owner open `.reseller/activate.txt` in the file manager. An optional **Open bot** button can read it on demand. Accept only the current bot's exact `https://t.me/` path with a single `start=claim_…` parameter. Keep this value out of logs, caches, referrers and analytics. Hide the button when the file disappears. Do not copy a live activation link into a template.

The link lasts up to ten minutes. The owner taps **Start → Confirm ownership** in Telegram. A plain `/start` grants no rights. Restarting before confirmation replaces the link. After confirmation the client reuses its saved owner and registration. The bot requests approval before sending the token to Proxy Soxy. Direct the owner to the [current store setup guide](https://github.com/ProxySoxy/proxy-soxy-store/blob/v2.2.0/docs/STANDALONE.md#connect-your-store). The owner starts a request under **Settings → Connect Proxy Soxy** in the store dashboard. In [My stores in @ProxySoxyBot](https://t.me/ProxySoxyBot/proxies?startapp=stores), the owner grants viewing and purchasing permissions, sets limits and confirms purchases. Accepting ruble payments requires a separate checkbox. The owner then confirms purchases in the store dashboard.

### Keeping one copy online

For a Linux service, create a dedicated unprivileged user named `storebot`. Prepare `/srv/proxy-soxy-store` with the installer and virtual environment owned by that account. Provide `BOT_TOKEN` in the private panel or in `.env` with mode `0600`. This example user and path can be replaced.

```ini
[Unit]
Description=Proxy Soxy Reseller
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=storebot
WorkingDirectory=/srv/proxy-soxy-store
ExecStart=/srv/proxy-soxy-store/.venv/bin/python main.py
Restart=on-failure
RestartSec=10
RestartPreventExitStatus=2
TimeoutStopSec=90
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Save as `/etc/systemd/system/proxy-soxy-store.service`. Stop any interactive copy, then run `sudo systemctl daemon-reload` and `sudo systemctl enable --now proxy-soxy-store.service`. Check `systemctl is-active proxy-soxy-store.service`. Use `sudo systemctl stop proxy-soxy-store.service` for maintenance.

### Upgrades and recovery

The owner chooses a mode in **Updates** or via `/update`. **Stable** installs compatible updates in the same major version, **Patch** stays on the same major and minor, **Notify** asks you to install and **Manual** leaves checks to you. You can change your choice later. Until you confirm, the client stays on its current code.

On a signed installation the bot checks the platform cache every 5 to 15 minutes in background modes. Distribution is gradual. The client verifies the Sigstore signature from this project’s GitHub Actions workflow locally, version, compatibility and archive contents, finishes work in progress and tries the update. A failed start brings back the previous code with the current profile. If the update service is offline, the store keeps running. Modified installations, unsigned source builds and restricted hosts require a manual upgrade. The API, SDK and embedded checkout stay on the versions you deploy.

Keep the hidden state directory writable and persistent. Allow the Python supervisor to start a child interpreter. If the host disallows this, replace code through its panel. Never overwrite the profile or follow a moving Git branch. Upgrade 1.x, 2.0.0 and 2.1.0 once by hand.

1. Stage a verified client and dependencies separately. Retain the previous code and dependencies.
2. Stop the old instance, make an encrypted backup of `.reseller/`, `.env` and hosting settings. Retain the same token, user and source. Transfer the private directory including hidden files and permissions if moving hosts.
3. Switch the code while keeping the latest data. Start one instance and verify the owner menu, storefront and existing orders. If a previously bound shop asks for a new owner, stop and check the data mount.
4. To roll back, stop the process and restore the old code and dependencies. Keep the latest installation state, notification acknowledgements and message positions. Restore a matching private backup only for actual data loss. Store orders and fulfillment records remain on the platform.

## Установка в панели

Для BHost и других Python-хостингов используйте архив **Standalone** `client.zip`. Тарифы ротации загружаются из каталога платформы. Переменная `SOXY_ROTATION` нужна только для собственного сервера Embed или API.

Задайте в шаблоне одно обязательное закрытое поле `BOT_TOKEN`. Одинаковый архив подходит для самостоятельной установки и для панели. Ссылки на закреплённый выпуск `v2.2.0` и последнюю версию есть в [таблице загрузок](#hosting-panel-setup).

1. Скачайте `client.zip` и `SHA256SUMS` из одного выпуска. Следуйте перенаправлениям GitHub, но сохраняйте только постоянные ссылки. Выполните `sha256sum -c SHA256SUMS`. Если сумма не совпала, остановитесь. При смене версии скачайте оба файла с одного закреплённого тега.
2. Распакуйте архив в пустой приватный каталог. В корне находятся `main.py`, `requirements.txt`, `src/`, `docs/`, инструкции, лицензия и `.env.example`. Используйте этот каталог как рабочий. На Python 3.12 в отдельном виртуальном окружении установите зависимости командой `python -m pip install -r requirements.txt`. Запустите `python main.py` от обычного пользователя.
3. Разрешите исходящий HTTPS на порт 443 к `api.telegram.org` и `reseller.soxydata.com` и длительный опрос Telegram. Витрина открывается по адресу `app.psnode.me`. Входящие порты, вебхук и собственный домен не требуются. Для скачивания архива и зависимостей установщику нужен доступ к GitHub и индексу Python или локальному хранилищу пакетов.
4. Выделите для каждой установки постоянный приватный каталог `.reseller/` рядом с `main.py`. Нужны запись, блокировка файлов, синхронизация и атомарное переименование. На Linux используйте права `0700` для каталога и `0600` для файлов. Исключите одновременный запуск двух копий бота.
5. Скрывайте `BOT_TOKEN` в панели, не записывайте его в журнал, адреса и команды. `INSTALL_SOURCE` по умолчанию равен `self`. Для аналитики можно задать `host:example`, `partner:example` или `bhost`. Это поле не даёт прав доступа.
6. Покажите владельцу установки `.reseller/activate.txt` в закрытом файловом менеджере. Для кнопки «Открыть бота» читайте файл при каждом нажатии и проверяйте адрес текущего бота на `https://t.me/` с единственным параметром `start=claim_…`. Не помещайте ссылку в кеш, журналы и аналитику. Скройте кнопку при исчезновении файла. Без доступа к приватным файлам владелец может [узнать свой ID](STANDALONE.ru.md#как-узнать-свой-id) и указать `OWNER_ID` до регистрации.
7. За 10 минут владелец должен открыть ссылку и нажать «Старт → Подтвердить владение». После перезапуска до подтверждения появится новая ссылка. После привязки клиент использует сохранённого владельца. Передачу токена владелец подтверждает отдельно. Покажите ему [актуальную инструкцию по подключению](https://github.com/ProxySoxy/proxy-soxy-store/blob/v2.2.0/docs/STANDALONE.ru.md#подключение-магазина). В кабинете своего бота владелец нажимает **Настройки → Подключить Proxy Soxy**. В разделе [«Мои магазины» в @ProxySoxyBot](https://t.me/ProxySoxyBot/proxies?startapp=stores) он разрешает просмотр и закупки, задаёт лимиты и подтверждает закупки. Для рублёвых оплат нужна отдельная галочка. Затем владелец подтверждает закупки в кабинете магазина.
8. Для постоянной работы используйте [пример systemd](#keeping-one-copy-online) или аналог в панели. Перед заменой файлов отправьте `SIGTERM` и дождитесь завершения процесса. При ошибке настроек с кодом 2 проверьте параметры до следующего запуска.

В разделе **«Обновления»** или командой `/update` владелец выбирает режим. **Стабильные версии** устанавливаются в пределах текущей основной версии. **Только исправления** сохраняют первые две цифры версии. Можно получать только уведомления или проверять обновления вручную. До подтверждения код остаётся прежним. Выбор можно изменить.

В фоновых режимах подписанный клиент проверяет кеш платформы раз в 5-15 минут. Распространение идёт поэтапно. Клиент локально проверяет подпись Sigstore от GitHub Actions этого проекта, совместимость и содержимое архива, завершает текущие операции и пробует запустить новую версию. При неудачном старте возвращается прежний код с актуальным профилем. Если сервис обновлений недоступен, магазин продолжает работать. Для изменённых сборок, исходников без ключа и хостингов с ограничениями используйте ручное обновление. Версии API, SDK и виджета остаются под вашим контролем.

Для фоновой установки нужны постоянный каталог `.reseller` с правом записи и запуск дочернего процесса Python. При ограничениях хостинга используйте замену кода в панели. С версий 1.x, 2.0.0 и 2.1.0 перейдите один раз вручную. Подготовьте новый архив и зависимости отдельно. Остановите клиент и сохраните зашифрованную резервную копию `.reseller/`, `.env` и настроек хостинга. Смените код, сохранив актуальные данные, права и переменные. Запустите одну копию. Проверьте владельца, витрину и прежние заказы. Если существующий магазин предлагает назначить владельца, остановите клиент и проверьте подключение диска.

Для отката верните прежний код и зависимости с актуальным состоянием. Не заменяйте новые отметки обработки событий старыми. Восстанавливайте приватную копию данных только при их фактической потере. Заказы и выдачи хранятся на платформе.

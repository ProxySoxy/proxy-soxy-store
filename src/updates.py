"""Local owner consent and a single, isolated stable release worker."""
import hashlib
import json
import secrets
import sys
import time
from queue import Empty, Full, Queue
from threading import Lock

from . import launcher, release
from .api import RemoteError
from .config import read_private, save

VERSION = release.VERSION
MODES = ("stable", "patch", "notify", "manual")
LABELS = {"stable": ("Стабильные · рекомендуем", "Stable · recommended"),
          "notify": ("Только уведомления", "Notify me"), "patch": ("Только исправления PATCH", "Only PATCH fixes"),
          "manual": ("Только вручную", "Manual only")}


def delay(failures=0):
    # Spread the first check too. An outage must not cause a synchronized retry.
    if failures:
        return min(3600, 300 * 2 ** min(4, failures - 1)) + secrets.randbelow(301)
    return 300 + secrets.randbelow(601)


def eligible(mode, version):
    old, new = release.semver(VERSION), release.semver(version)
    return new > old and ((mode == "stable" and old[0] == new[0]) or (mode == "patch" and patch(version)))


def patch(version):
    old, new = release.semver(VERSION), release.semver(version)
    return old[:2] == new[:2] and new > old


def now():
    return int(time.time())


class Updates:
    def __init__(self, bot):
        self.bot = bot
        self.jobs = Queue(maxsize=12)
        self.lock = Lock()
        self.buttons = {}
        self.settings = None
        self.next = now() + delay()
        self.failures = 0
        self.last = 0
        self.offer = None
        self.notice = ""
        self.syncing = False
        self.managed = "manual"

    def load(self):
        self.home = self.bot.state.path.parent
        self.file = self.home / "updates.json"
        existing = json.loads(read_private(self.file)) if self.file.exists() else {}
        # A new owner or different installation cannot inherit previous consent.
        identity = hashlib.sha256((self.bot.state.data["key"] + str(self.bot.owner)).encode()).hexdigest()
        if existing.get("identity") != identity:
            existing = dict(identity=identity, mode="notify", events=[], sequence=0, generation=0,
                            en=self.bot.owner_en)
        if existing.get("mode") not in MODES:
            raise ValueError()
        self.settings = existing
        self.refresh_management()

    def refresh_management(self):
        self.managed = launcher.management(self.home, probe=True)
        mode = self.settings["mode"]
        if not release.ROOT_KEY:
            self.settings["mode"] = "manual"
        elif self.managed != "native" and mode in ("stable", "patch"):
            # Never silently reinstate consent after moving to another host
            # or switching to a locally maintained fork.
            self.store(mode="notify", prompted=False)
        return self.managed

    def store(self, **fields):
        data = self.settings | fields
        save(self.file, data)
        self.settings = data

    def authorized(self):
        shop = self.bot.shop
        return bool(shop and shop.verified and shop.store == self.bot.state.data["store"]
                    and self.bot.state.data["owner"] == self.bot.owner and not self.bot.stop.is_set())

    def queue(self, action, en=None, value=""):
        if not self.authorized():
            return
        with self.lock:
            if action == "sync" and self.syncing:
                return
            try:
                self.jobs.put_nowait((action, en, value))
                if action == "sync":
                    self.syncing = True
            except Full:
                return

    def callback(self, query):
        # Bot.callback has already checked sender, private destination and origin.
        with self.lock:
            record = self.buttons.pop(query["data"], None)
        if not record or record[0] != query["message"]["message_id"] or record[1] < time.monotonic():
            # A button surviving a restart can only open a fresh menu, never repeat consent.
            self.queue("menu")
        else:
            self.queue(*record[2])
        self.bot.api.telegram("answerCallbackQuery", {"callback_query_id": query["id"]}, timeout=3)

    def send(self, message, rows=()):
        if not self.authorized():
            return
        keyboard, commands = [], {}
        for title, action, *param in rows:
            key = "up:" + secrets.token_hex(16)
            commands[key] = (action, self.en, param[0] if param else "")
            keyboard.append([{"text": title, "callback_data": key}])
        if keyboard:
            keyboard.append([{"text": self.t("Кабинет владельца", "Dashboard"),
                              "web_app": {"url": self.bot.shop.url(True) + "#updates"}}])
        sent = self.bot.send(self.bot.owner, message, keyboard)
        if isinstance(sent, dict) and type(sent.get("message_id")) is int:
            with self.lock:
                for key, command in commands.items():
                    self.buttons[key] = (sent["message_id"], time.monotonic()+86400, command)
                while len(self.buttons) > 96:
                    self.buttons.pop(next(iter(self.buttons)))
            return True

    @property
    def en(self):
        return bool(self.settings["en"])

    def t(self, ru, en):
        return en if self.en else ru

    def event(self, version, status, code="", **fields):
        item = dict(id=secrets.token_hex(16), version=version, status=status, code=code, at=now())
        self.store(events=(self.settings["events"]+[item])[-20:], **fields)

    def exchange(self, kind):
        return self.bot.api.updates(dict(kind=kind, version=VERSION, python="%d.%d" % sys.version_info[:2],
                                         api=release.API_VERSION, mode=self.settings["mode"],
                                         managed=self.managed, events=self.settings["events"]))

    def report(self):
        try:
            self.exchange("report")
        except RemoteError:
            pass  # The journal is sent again at the next check.

    def fetch(self):
        self.offer = None
        self.notice = ""
        self.refresh_management()
        data = self.exchange("check")
        self.last = now()
        if not release.ROOT_KEY:
            return  # Report our version, but accept no remote updates in a manual build.
        env = data.get("envelope")
        if data == {"status":"current", "envelope":None}:
            self.notice = self.t("Нет доступных обновлений.", "No updates available.")
            return
        if data.get("status") not in ("available", "paused", "revoked"):
            raise ValueError()
        try:
            m = release.verify(env)
        except release.ReleaseError as exc:
            if str(exc) == "missing_dependency":
                self.notice = self.t("Обновите зависимости через панель хостинга по requirements.txt.",
                                     "Install requirements.txt in your hosting panel.")
                return
            raise
        seal = hashlib.sha256(release.canonical(env)).hexdigest()
        d = self.settings
        if (m["sequence"] < d["sequence"] or m["generation"] < d["generation"]
                or (m["sequence"] == d["sequence"] and d["seal"] != seal)
                or release.semver(m["version"]) < release.semver(d.get("highest", VERSION))):
            raise release.ReleaseError("stale")
        blocked = (data["status"]=="revoked" or m["version"] in m["revoked"]
                   or d.get("revoked")==m["version"])
        self.store(sequence=m["sequence"], seal=seal, generation=m["generation"], highest=m["version"],
                   revoked=m["version"] if blocked else "")
        if blocked or m["paused"] or data["status"]!="available":
            self.notice = self.t("Распространение приостановлено.", "Distribution paused.")
            return
        if m["version"] == VERSION:
            self.notice = self.t("Установлена последняя версия.", "Up to date.")
            return
        if not release.compatible(m, VERSION):
            self.notice = self.t("Требуется ручная установка через панель хостинга.",
                                 "Update manually using the hosting panel.")
            return
        release.require_upgrade(m, current=VERSION, floor=d["sequence"], generation=d["generation"])
        self.offer = env
        self.notice = ""

    def instructions(self):
        if self.managed == "docker" or launcher.docker():
            return self.t("Обновите образ Docker и пересоздайте контейнер с тем же томом .reseller и настройками.",
                          "Update the Docker image and recreate the container with the same .reseller volume and settings.")
        if self.managed == "modified":
            return self.t("Обнаружены изменения в коде. Сохраните свою копию и перенесите изменения вручную "
                          "перед переходом на новую версию. Ваши файлы останутся на месте.",
                          "Local code changes detected. Back up your fork and merge the new version manually. "
                          "Your files will stay in place.")
        return self.t("Обновите клиент через панель хостинга. Остановите бота. Сохраните .env и .reseller, "
                      "замените файлы клиента из проверенного выпуска и запустите python main.py. Подробности в README.",
                      "Use the hosting panel. Stop the bot. Keep .env and .reseller, replace the client files "
                      "from a verified release and run python main.py. See README.")

    def preferences(self):
        modes = MODES if self.managed == "native" else ("notify", "manual")
        message = self.t("Как обновлять магазин?", "How would you like to update your store?")
        if self.managed == "native":
            message += self.t(
                "\n\nСтабильные обновления включают совместимые улучшения и исправления. PATCH включает "
                "только исправления. При автообновлении бот сам перезапустится и сохранит настройки.",
                "\n\nStable includes compatible improvements and fixes. PATCH installs fixes only. "
                "Automatic updates restart the bot and keep your settings.")
        else:
            message += "\n\n" + self.instructions()
        message += self.t("\n\nИзменить выбор можно в кабинете или через /update.",
                          "\n\nChange your preference in the dashboard or with /update.")
        return self.send(message, [(LABELS[m][self.en], "mode", m) for m in modes])

    def welcome(self):
        if (release.ROOT_KEY and self.settings["mode"] == "notify"
                and not self.settings.get("prompted") and self.preferences()):
            self.store(prompted=True)
            self.report()

    def menu(self, announce=False, news=False):
        t = self.t
        rows = []
        message = t("Обновления магазина", "Store updates") + "\n\n" + VERSION
        if self.offer:
            m = self.offer["manifest"]
            version = m["version"]
            message = t("🚀 Доступно обновление магазина", "🚀 Store update available")
            message += "\n\n" + VERSION + " → " + version + "\n\n" + m["notes"]["en" if self.en else "ru"]
            message += t("\n\nНастройки и данные магазина сохранятся.", "\n\nYour data and settings are kept.")
            if self.managed == "native" and self.settings.get("attempt") != version:
                rows.append((t("Обновить сейчас", "Update now"), "confirm", version))
            elif self.managed == "native":
                message += "\n\n" + self.instructions()
            if not news:
                rows.append((t("Что нового", "What's new"), "news"))
            if announce:
                rows.append((t("Напомнить позже", "Remind me later"), "later", version))
        elif self.notice:
            message += "\n" + self.notice
        if self.managed != "native":
            message += "\n\n" + self.instructions()
        if not announce:
            rows += [(t("Проверить обновления", "Check for updates"), "check"),
                     (t("Настройки обновлений", "Preferences"), "settings"),
                     (t("История обновлений", "Update history"), "history")]
        self.send(message, rows)

    def install(self, version, automatic=False):
        if not self.authorized() or (automatic and not eligible(self.settings["mode"], version)):
            return
        if self.settings.get("attempt") == version:
            return self.manual()
        try:
            self.fetch()
            if self.managed != "native":
                return self.manual()
            if not self.offer or self.offer["manifest"]["version"] != version:
                return self.menu()
            env = self.offer
            m = env["manifest"]
            launcher.preflight(self.home, m["size"])
            raw = self.bot.api.updates(dict(kind="archive", sha256=m["sha256"]))
            release.unpack(m, raw)
            self.event(version, "installing")
            self.report()
            self.fetch()  # A pause, revocation or rollout change during transfer cancels activation.
            if env != self.offer or not self.authorized() or self.managed != "native":
                self.event(version, "error", "stale")
                self.report()
                return self.menu()
            # No network wait between the final permission check and staging.
            # A crash before launch.json commits must permit a later retry.
            launcher.stage(self.home, env, raw)
            self.bot.restarting = True
            self.bot.stop.set()
        except (OSError, ValueError, RemoteError, launcher.UpdateError) as exc:
            code = getattr(exc, "code", "network" if isinstance(exc, RemoteError) else "invalid")
            if code not in ("storage","permissions","incompatible","invalid","busy","stale","network","broken","modified","docker"):
                code = "invalid"
            manual = code in ("storage","permissions","incompatible","broken","modified","docker")
            if code in ("modified", "docker"):
                self.managed = code
            if automatic and not manual:
                self.next = now() + max(delay(failures=1), getattr(exc, "retry", 0))
                last = self.settings["events"][-1:] or [{}]
                if last[0].get("version") == version and last[0].get("code") == code:
                    return
            self.event(version, "manual" if manual else "error", code, attempt=version if manual else "")
            self.report()
            if manual:
                return self.manual()
            if automatic:
                return  # Keep serving and retry silently on the next staggered check.
            self.send(self.t("Не удалось установить обновление. Текущая версия сохранена. Откройте /update для повтора.",
                             "Update failed. The current version was kept. Use /update to retry."))

    def manual(self):
        self.send(self.instructions())

    def finish(self):
        result = launcher.result(self.home)
        if result and result["id"] != self.settings.get("result"):
            status, version = result["status"], result["version"]
            self.event(version, status, result=result["id"], attempt="" if status=="success" else version)
            self.report()
            if status == "manual":
                return self.manual()
            self.send(self.t("✅ Бот обновлён до ", "✅ Bot updated to ") + VERSION if status == "success" else
                      self.t("Обновление отменено. Восстановлена версия ", "Update rolled back. Restored version ") + VERSION)

    def check(self, manual):
        self.fetch()
        self.failures = 0
        self.next = now() + delay()
        if manual:
            return self.menu()
        if not self.offer or self.settings["mode"] == "manual":
            return
        v = self.offer["manifest"]["version"]
        if self.settings.get("attempt") == v:
            return
        if self.managed == "native" and eligible(self.settings["mode"], v):
            return self.install(v, automatic=True)
        due = self.settings.get("remind", 0)
        if self.settings.get("announced") != v or (due and now() >= due):
            self.menu(announce=True)
            self.store(announced=v, remind=0)

    def handle(self, action, en, param):
        if en is not None and en != self.en:
            self.store(en=en)
        t = self.t
        # No trusted root means a manual release. Keep version/help usable offline
        # and never present an installation or automatic update prompt.
        if not release.ROOT_KEY:
            if action == "sync":
                return self.fetch()
            if launcher.docker():
                return self.manual()
            self.send(t("Установлен клиент ", "Installed client ") + VERSION +
                          t("\n\nОбновляйте вручную. Сверьте client.zip с SHA256SUMS, остановите бота, "
                            "сохраните .reseller/ и .env, замените файлы и запустите python main.py.",
                            "\n\nUpdate manually. Verify client.zip against SHA256SUMS, stop the bot, "
                            "keep .reseller/ and .env, replace the files and run python main.py.") +
                          "\n\nhttps://github.com/ProxySoxy/proxy-soxy-store/releases/latest")
            return
        if action == "intent":
            item = self.bot.api.updates(dict(kind="intent", challenge=param))
            action, param = item.get("action"), item.get("param")
            if action == "install":
                action = "confirm"
            elif action != "mode":
                return
        if action == "sync":
            return self.fetch()
        if action in ("menu","check","news"):
            if now()-self.last > (10 if action=="check" else 300):
                return self.check(True)
            return self.menu(news=action=="news")
        if action == "confirm":
            release.semver(param)
            self.fetch()
            if self.managed != "native" or not self.offer or self.offer["manifest"]["version"] != param:
                return self.menu()
            self.send(t("Установить версию ", "Install version ") + param + "?" +
                      t(" Бот перезапустится.", " The bot will restart."),
                      [(t("Подтвердить обновление","Confirm update"),"install",param)])
        elif action == "install":
            self.install(param)
        elif action == "later" and param == self.settings.get("announced"):
            self.store(remind=now()+86400)
            self.send(t("Напомню через сутки.", "I'll remind you tomorrow."))
        elif action == "settings":
            self.refresh_management()
            self.preferences()
        elif action in ("mode", "save") and param in MODES:
            if self.refresh_management() != "native" and param in ("stable", "patch"):
                return self.manual()
            if action == "mode":
                note = ""
                if param == "patch":
                    note = t(" Исправления PATCH будут устанавливаться автоматически с перезапуском бота.",
                             " PATCH releases will install automatically and restart the bot.")
                elif param == "stable":
                    note = t(" Совместимые обновления в пределах основной версии будут устанавливаться "
                             "автоматически с перезапуском бота.",
                             " Compatible updates in the same major version will install automatically "
                             "and restart the bot.")
                self.send(t("Выбрать режим «", "Switch to “")+LABELS[param][self.en]+t("»?", "”?")+note,
                          [(t("Подтвердить", "Confirm"),"save",param)])
                return
            self.store(mode=param, remind=0, prompted=True)
            self.next = now()+delay()
            self.report()
            self.send(t("Сохранено. ", "Saved. ")+LABELS[param][self.en])
        elif action == "history":
            events = self.settings["events"]
            labels = {"success":("Установлено","Installed"), "rollback":("Откат","Restored"),
                      "installing":("Установка","Installing"), "manual":("Через панель","Use panel"),
                      "error":("Ошибка","Error")}
            self.send("\n".join(e["version"]+" · "+labels[e["status"]][self.en] for e in events[::-1])
                      or t("Здесь появится история обновлений.","Your update history will appear here."))

    def run(self):
        started = False
        while not self.bot.stop.is_set():
            if not self.bot.connected.is_set() or not self.authorized():
                self.bot.stop.wait(1)
                continue
            action = ""
            try:
                if not self.settings:
                    self.load()
                if not started:
                    started = True
                    self.finish()
                    self.welcome()
                try:
                    action, en, param = self.jobs.get(timeout=1)
                except Empty:
                    if now() >= self.next and (self.settings["mode"] != "manual" or not release.ROOT_KEY):
                        self.check(False)
                    continue
                self.handle(action,en,param)
            except Exception as exc:
                # The optional worker must not block polling, pre-checks or acknowledgements.
                self.offer = None
                self.failures += 1
                self.next = now()+max(delay(failures=self.failures), getattr(exc, "retry", 0))
                if action and action!="sync":
                    try:
                        if not self.settings:
                            self.bot.send(self.bot.owner, "Проверьте права на каталог .reseller в панели хостинга. "
                                          "Check .reseller permissions in your hosting panel.", [])
                        else:
                            self.send(self.t("Не удалось проверить версию. Повторите /update позже.",
                                         "Could not check the version. Try /update later."))
                    except Exception:
                        pass
                self.bot.stop.wait(1 if self.settings else 60)
            finally:
                if action == "sync":
                    with self.lock:
                        self.syncing = False

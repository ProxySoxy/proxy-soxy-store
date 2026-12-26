"""Private, per-installation configuration and crash-safe checkpoints."""

import getpass
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class SetupError(Exception):
    """Only raise with a safe, fixed diagnostic."""


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    owner: int | None
    source: str


def read_private(path: Path) -> str:
    if path.is_symlink():
        raise SetupError("Ссылка вместо файла настроек. Укажите обычный файл.")
    with path.open("r", encoding="utf-8-sig") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise SetupError("Недопустимый файл настроек.")
        if os.name == "posix":
            if info.st_uid != os.getuid():
                raise SetupError("Файл настроек должен принадлежать пользователю бота.")
            if info.st_mode & 0o077:
                os.fchmod(file.fileno(), 0o600)
        return file.read()


def save(path: Path, data: dict):
    save_text(path, json.dumps(data))


def save_text(path: Path, text: str):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
        if os.name == "posix":
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    finally:
        Path(temp).unlink(missing_ok=True)


@contextmanager
def locked(root: Path, *, inherit=False):
    home = root / ".reseller"
    home.mkdir(mode=0o700, exist_ok=True)
    if home.is_symlink() or (os.name == "posix" and home.stat().st_uid != os.getuid()):
        raise SetupError("Проверьте владельца каталога .reseller.")
    if os.name == "posix":
        home.chmod(0o700)
    path = home / "lock"
    if path.is_symlink():
        raise SetupError("Проверьте файл блокировки.")
    with path.open("a+b") as lock:
        if os.name == "posix":
            info = os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise SetupError("Проверьте файл блокировки.")
            os.fchmod(lock.fileno(), 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SetupError("Бот уже запущен или каталог не поддерживает блокировку.") from None
        yield (home, lock.fileno()) if inherit else home


def console(label):
    # Refuse the echoing fallback, including on hosting consoles without a PTY.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(label + " (hidden / ввод скрыт): ").strip()
        except (EOFError, OSError, getpass.GetPassWarning):
            raise SetupError(f"Нет защищённого ввода. Укажите {label} в закрытой панели или .env.") from None


def load(root: Path, *, allow_missing_owner=False) -> Config:
    env = root / ".env"
    local = root / ".reseller" / "console.json"
    values = {}
    if env.is_symlink() or local.is_symlink():
        raise SetupError("Нужны обычные файлы .env и .reseller/console.json без ссылок.")
    if env.exists():
        for line in read_private(env).splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, eq, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not eq or key in values or key not in {"BOT_TOKEN", "OWNER_ID", "INSTALL_SOURCE"}:
                raise SetupError("Проверьте .env по образцу .env.example.")
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            values[key] = value
    saved = json.loads(read_private(local)) if local.exists() else {}
    if not isinstance(saved, dict):
        raise SetupError("Проверьте .reseller/console.json.")
    entered = {}
    for key, label in (("BOT_TOKEN", "BOT_TOKEN from @BotFather · Токен бота"),
                       ("OWNER_ID", "Your Telegram ID · Ваш числовой Telegram ID")):
        value = os.getenv(key) or values.get(key) or saved.get(key)
        if not value and not (key == "OWNER_ID" and allow_missing_owner):
            value = entered[key] = console(label)
        values[key] = value
    token, owner = values["BOT_TOKEN"], values["OWNER_ID"]
    source = os.getenv("INSTALL_SOURCE") or values.get("INSTALL_SOURCE") or "self"
    if not re.fullmatch(r"[1-9][0-9]{0,15}:[A-Za-z0-9_-]{30,128}", token):
        raise SetupError("Check BOT_TOKEN. Введите полный токен от @BotFather.")
    if not owner and allow_missing_owner:
        state = local.with_name("state.json")
        if state.exists() or state.is_symlink():
            raise SetupError("Установка уже настроена. Укажите прежний OWNER_ID в панели или .env.")
        owner = None
    elif not re.fullmatch(r"[1-9][0-9]{0,15}", owner) or int(owner) >= 2**52:
        raise SetupError("OWNER_ID — личный числовой Telegram ID владельца.")
    if not re.fullmatch(r"(?:self|bhost|(?:host|partner):[a-z0-9][a-z0-9_-]{0,31})", source):
        raise SetupError("Проверьте INSTALL_SOURCE. Примеры допустимых значений в .env.example.")
    if entered:
        save(local, saved | entered)
    return Config(token, int(owner) if owner else None, source)


def activation_digest(path: Path, username: str) -> bytes:
    """Deliver a one-use Telegram link ONLY to the mode-0600 file, return no URL or secret."""
    payload = "claim_" + secrets.token_urlsafe(24)
    save_text(path, f"https://t.me/{username}?start={payload}\n")
    return hashlib.sha256(("/start " + payload).encode()).digest()


def confirm_owner(root: Path, original: Config, uid: int) -> Config:
    """Persist only the confirmed ID. Keep any credentials in their original location."""
    if (original.owner is not None or type(uid) is not int or not 0 < uid < 2**52
            or str(uid) == original.token.partition(":")[0]
            or load(root, allow_missing_owner=True) != original):
        raise SetupError("Настройки изменились. Проверьте бота и перезапустите клиент.")
    local = root / ".reseller" / "console.json"
    saved = json.loads(read_private(local)) if local.exists() else {}
    save(local, saved | {"OWNER_ID": str(uid)})
    return Config(original.token, uid, original.source)


def pilot_code(root: Path) -> str:
    """Read an unregistered checkpoint only. Never load credentials, lock or repair files."""
    invalid = "Для сверки нужна установка без подключённого магазина. Проверьте первый запуск и права."
    if os.name != "posix":
        raise SetupError("Используйте закрытый терминал POSIX.")

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise SetupError(invalid)
        return obj

    try:
        # Keep the directory pinned and refuse links, open permissions and special files.
        flags = os.O_RDONLY | os.O_NOFOLLOW
        home = os.open(root / ".reseller", flags | os.O_DIRECTORY)
        try:
            directory = os.fstat(home)
            if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o700:
                raise SetupError(invalid)
            with os.fdopen(os.open("state.json", flags | os.O_NONBLOCK, dir_fd=home), "rb") as file:
                info = os.fstat(file.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or not 1 <= info.st_size <= 65536):
                    raise SetupError(invalid)
                raw = file.read(info.st_size + 1)
                if len(raw) != info.st_size:
                    raise SetupError(invalid)
        finally:
            os.close(home)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise SetupError(invalid) from None
    if (not isinstance(data, dict)
            or set(data) != {"bot", "owner", "key", "store", "offset", "ack", "seen_pairs"}
            or any(type(data[k]) is not int or not 0 < data[k] < 2**52 for k in ("bot", "owner"))
            or data["bot"] == data["owner"] or data["store"] != "" or data["seen_pairs"] != []
            or type(data["offset"]) is not int or data["offset"] < 0
            or type(data["ack"]) is not int or data["ack"] != 0
            or not isinstance(data["key"], str) or not re.fullmatch("[a-f0-9]{64}", data["key"])):
        raise SetupError(invalid)
    return hashlib.sha256(data["key"].encode("ascii")).hexdigest()


class State:
    """No customer identities or messages in checkpoints."""

    def __init__(self, home: Path, config: Config, rotate=False, *, fix_owner=False):
        if config.owner is None:
            raise SetupError("Укажите личный OWNER_ID.")
        self.path = home / "state.json"
        self.lock = threading.Lock()
        bot = int(config.token.partition(":")[0])
        if self.path.is_symlink():
            raise SetupError("Восстановите обычный файл .reseller/state.json из резервной копии.")
        if fix_owner and (rotate or not self.path.exists()):
            raise SetupError("Для исправления нужен прежний каталог .reseller и тот же бот.")
        if self.path.exists():
            data = json.loads(read_private(self.path))
            if not isinstance(data, dict) or type(data.get("bot")) is not int or data["bot"] != bot:
                raise SetupError("Данные принадлежат другому боту. Проверьте настройки.")
            if type(data.get("owner")) is not int or not 0 < data["owner"] < 2**52:
                raise SetupError("Восстановите .reseller/state.json из резервной копии.")
            if data["owner"] != config.owner and (not fix_owner or data.get("ack") != 0):
                raise SetupError("OWNER_ID изменён. Верните прежний ID. До подтверждения бота "
                                 "опечатку можно исправить командой python main.py --fix-owner.")
            if (not re.fullmatch("[a-f0-9]{64}", data.get("key", ""))
                    or type(data.get("offset")) is not int or data["offset"] < 0
                    or type(data.get("ack")) is not int or data["ack"] < 0
                    or not isinstance(data.get("store"), str)
                    or not re.fullmatch("(?:[a-f0-9]{32})?", data["store"])):
                raise SetupError("Восстановите .reseller/state.json из резервной копии.")
        else:
            data = {"bot": bot, "owner": config.owner, "offset": 0, "ack": 0, "store": ""}
        if rotate or not self.path.exists():
            data.update(key=secrets.token_hex(32), store="", ack=0, seen_pairs=[])
            save(self.path, data)
        self.data = data

    def update(self, **fields):
        with self.lock:
            data = self.data | fields
            save(self.path, data)
            self.data = data

"""Verification for the stable client channel. No networking or code execution."""
import ast
import hashlib
import io
import json
import re
import stat
import sys
import time
import zipfile

from . import __version__ as VERSION

# This build uses manual installation. A future signed channel must pin a verified
# public key before distributing a client that accepts automatic updates.
ROOT_KEY = ""
API_VERSION = 1
MAX_ARCHIVE = 4 * 1024 * 1024
MAX_ENVELOPE = 32768
FILES = frozenset({
    "main.py", "LICENSE", ".env.example", "requirements.txt", "README.md",
    "README.en.md", "README.ru.md", "docs/HOSTING.md",
    *(f"src/{name}.py" for name in (
        "__init__", "api", "bot", "config", "launcher", "runtime", "updates", "release")),
    *(f"docs/screens/{view}-{lang}.png"
      for view in ("catalog", "design", "rotation") for lang in ("ru", "en")),
})
_FIELDS = frozenset("version sequence generation issued released expires python api minimum "
                    "notes paused revoked size sha256 files".split())
_COMPONENT = r"(?:0|[1-9][0-9]{0,8})"
_DAY = 86400


class ReleaseError(ValueError):
    """Fixed codes only. Data received from a remote endpoint is never echoed."""


def _check(condition, code="invalid_manifest"):
    if not condition:
        raise ReleaseError(code)


def semver(text):
    """Only final SemVer versions are eligible for this stable channel."""
    _check(isinstance(text, str) and re.fullmatch(r"\.".join([_COMPONENT] * 3), text),
           "invalid_version")
    return tuple(map(int, text.split(".")))


def _hex(text, length):
    _check(isinstance(text, str) and len(text) == 2 * length and re.fullmatch("[0-9a-f]+", text))
    return bytes.fromhex(text)


def _positive(value):
    return type(value) is int and 0 < value < 2**53


def canonical(obj):
    try:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise ReleaseError("invalid_manifest") from None


def signed_bytes(kind, payload):
    _check(kind in ("certificate", "manifest"))
    return b"ProxySoxy/ProxySoxy-Reseller:stable:v1:" + kind.encode() + b"\0" + canonical(payload)


def _verify_signature(pin, signature, kind, payload):
    # A missing optional host dependency must not stop a running store.
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except (ImportError, OSError):
        raise ReleaseError("missing_dependency") from None
    try:
        key = Ed25519PublicKey.from_public_bytes(_hex(pin, 32))
        key.verify(_hex(signature, 64), signed_bytes(kind, payload))
    except (ValueError, InvalidSignature):
        raise ReleaseError("bad_signature") from None


def verify(envelope, *, root=None, installed=False, now=None):
    """Authenticate delegated metadata. Only integrity checks on installed code skip expiry."""
    pin = ROOT_KEY if root is None else root
    _check(pin, "missing_root")
    _check(type(envelope) is dict and set(envelope) == {
        "certificate", "authorization", "manifest", "signature"})
    _check(len(canonical(envelope)) <= MAX_ENVELOPE)
    cert, m = envelope["certificate"], envelope["manifest"]
    _check(type(cert) is dict and set(cert) == {"key", "expires", "generation"})
    _check(type(m) is dict and set(m) == _FIELDS)
    _check(cert["key"] != pin and _positive(cert["generation"]) and _positive(cert["expires"]))
    _verify_signature(pin, envelope["authorization"], "certificate", cert)
    _verify_signature(cert["key"], envelope["signature"], "manifest", m)
    _check(all(_positive(m[k]) for k in (
        "api", "size", "sequence", "generation", "issued", "released", "expires")))
    _check(m["generation"] == cert["generation"] and m["size"] <= MAX_ARCHIVE)
    _check(m["released"] <= m["issued"] < m["expires"] <= cert["expires"])
    _check(m["expires"] - m["issued"] <= 14 * _DAY)
    if not installed:
        now = int(time.time()) if now is None else now
        _check(m["issued"] <= now < m["expires"], "expired")
    _check(type(m["paused"]) is bool and type(m["revoked"]) is list)
    _check(semver(m["minimum"]) <= semver(m["version"]))
    for version in m["revoked"]:
        semver(version)
    _check(type(m["python"]) is str and re.fullmatch(_COMPONENT + r"\." + _COMPONENT, m["python"]))
    _check(type(m["notes"]) is dict and set(m["notes"]) == {"ru", "en"})
    for text in m["notes"].values():
        _check(isinstance(text, str) and 1 <= len(text.strip()) <= len(text) <= 1200
               and all(c.isprintable() or c == "\n" for c in text))
    _hex(m["sha256"], 32)
    _check(type(m["files"]) is dict and set(m["files"]) == FILES)
    for digest in m["files"].values():
        _hex(digest, 32)
    return m


def compatible(m, current=VERSION, python=None, api=API_VERSION):
    runtime = sys.version_info if python is None else python
    return (tuple(runtime[:2]) >= tuple(map(int, m["python"].split(".")))
            and m["api"] == api and semver(current) >= semver(m["minimum"]))


def require_upgrade(m, current=VERSION, *, floor=0, generation=0):
    _check(m["sequence"] >= floor and m["generation"] >= generation, "stale")
    _check(not m["paused"], "paused")
    _check(m["version"] not in m["revoked"], "revoked")
    _check(semver(m["version"]) > semver(current), "stale")
    _check(compatible(m, current), "incompatible")


def _literal(body, name):
    try:
        tree = ast.parse(body.decode("utf-8"))
    except (TypeError, ValueError, SyntaxError, RecursionError):
        raise ReleaseError("invalid_code") from None
    values = [node.value.value for node in tree.body if isinstance(node, ast.Assign)
              and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
              and node.targets[0].id == name and isinstance(node.value, ast.Constant)]
    _check(len(values) == 1, "invalid_code")
    return values[0]


def validate_contents(m, files, *, root=None):
    """Check all staged bytes and immutable trust identity again before startup."""
    pin = ROOT_KEY if root is None else root
    _check(set(files) == FILES and set(m["files"]) == FILES, "archive_layout")
    for path in FILES:
        _check(hashlib.sha256(files[path]).hexdigest() == m["files"][path], "file_hash")
    _check(_literal(files["src/__init__.py"], "__version__") == m["version"], "version_mismatch")
    _check(pin and _literal(files["src/release.py"], "ROOT_KEY") == pin, "root_mismatch")
    _check(_literal(files["src/release.py"], "API_VERSION") == m["api"], "api_mismatch")


def package(files):
    """Canonical flat ZIP, stored without compression and without host metadata."""
    _check(set(files) == FILES, "archive_layout")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in sorted(FILES):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, files[name])
    _check(buf.tell() <= MAX_ARCHIVE, "archive_size")
    return buf.getvalue()


def unpack(m, raw, *, root=None):
    """Never use archive paths for writes, nor decompress untrusted input."""
    _check(type(raw) is bytes and len(raw) == m["size"] <= MAX_ARCHIVE, "archive_size")
    _check(hashlib.sha256(raw).hexdigest() == m["sha256"], "archive_hash")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            _check(archive.namelist() == sorted(FILES), "archive_layout")
            files = {}
            for info in archive.infolist():
                _check(info.orig_filename == info.filename and not info.flag_bits and not info.extra
                       and stat.S_ISREG(info.external_attr >> 16)
                       and info.compress_type == zipfile.ZIP_STORED
                       and info.compress_size == info.file_size <= MAX_ARCHIVE, "archive_layout")
                files[info.filename] = archive.read(info)
    except ReleaseError:
        raise
    except (ValueError, zipfile.BadZipFile, NotImplementedError, OSError, EOFError):
        raise ReleaseError("archive_layout") from None
    _check(package(files) == raw, "archive_layout")
    validate_contents(m, files, root=root)
    return files

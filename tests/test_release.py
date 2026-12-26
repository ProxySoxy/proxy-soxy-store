"""Ephemeral offline signers. No keys or test hooks are shipped in client.zip."""
import copy
import hashlib
import io
import re
import stat
import time
import unittest
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src import release

_ROOT = Ed25519PrivateKey.generate()
_SIGNER = Ed25519PrivateKey.generate()
PIN = _ROOT.public_key().public_bytes_raw().hex()


def _signed(cert, manifest, signer=_SIGNER):
    return dict(certificate=cert, authorization=_ROOT.sign(release.signed_bytes("certificate", cert)).hex(),
                manifest=manifest, signature=signer.sign(release.signed_bytes("manifest", manifest)).hex())


def sign(files=None, version="1.0.1", **changes):
    if files is None:
        files = {f: (Path(__file__).resolve().parents[1] / f).read_bytes() for f in release.FILES}
    files = dict(files)
    files["src/__init__.py"] = re.sub(rb"(?m)^__version__\s*=.*$",
                                       f'__version__ = "{version}"'.encode(), files["src/__init__.py"])
    files["src/release.py"] = re.sub(rb"(?m)^ROOT_KEY\s*=.*$",
                                      f'ROOT_KEY = "{PIN}"'.encode(), files["src/release.py"])
    raw = release.package(files)
    now = int(time.time())
    cert = dict(key=_SIGNER.public_key().public_bytes_raw().hex(), generation=1, expires=now + 10 * 86400)
    m = dict(version=version, generation=1, sequence=1, released=now, issued=now,
             expires=now + 86400, python="3.12", api=1, minimum="1.0.0",
             notes=dict(ru="Обновление клиента", en="Client update"), paused=False, revoked=[],
             size=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
             files={p: hashlib.sha256(v).hexdigest() for p, v in files.items()})
    m.update(changes)
    return _signed(cert, m), raw


class Releases(unittest.TestCase):
    def setUp(self):
        self.envelope, self.raw = sign()
        self.m = release.verify(self.envelope, root=PIN)

    def test_stable_versions(self):
        for v in ("1.0.1", "1.1.0", "2.6.10"):
            m = release.verify(sign(version=v)[0], root=PIN)
            release.require_upgrade(m, "1.0.0")
        for v in ("1.01.2", "1.1", "v1.0.0", "1.1.1-rc.3", "2.0.2+local", "1.2.3\n", 42):
            with self.assertRaises(release.ReleaseError):
                release.semver(v)
        self.assertGreater(release.semver("1.2.10"), release.semver("1.2.9"))

    def test_blocked_or_incompatible(self):
        for changes in (dict(version="1.0.0"), dict(revoked=["1.0.1"]), dict(paused=True),
                        dict(api=3), dict(python="4.0"), dict(minimum="1.0.1")):
            m = release.verify(sign(**changes)[0], root=PIN)
            with self.assertRaises(release.ReleaseError):
                release.require_upgrade(m, "1.0.0")
        for field in ("floor", "generation"):
            with self.assertRaises(release.ReleaseError):
                release.require_upgrade(self.m, "1.0.0", **{field: 2})

    def test_root_rotation_and_expiry(self):
        next_key = Ed25519PrivateKey.generate()
        cert = dict(self.envelope["certificate"], key=next_key.public_key().public_bytes_raw().hex(),
                    generation=2)
        rotated = _signed(cert, dict(self.m, generation=2), next_key)
        release.require_upgrade(release.verify(rotated, root=PIN), "1.0.0", generation=2)
        for pin in ("", cert["key"], "bad"):
            with self.assertRaises(release.ReleaseError):
                release.verify(rotated, root=pin)
        for now in (self.m["issued"] - 1, self.m["expires"]):
            with self.assertRaises(release.ReleaseError):
                release.verify(rotated, root=PIN, now=now)
        release.verify(rotated, root=PIN, installed=True, now=self.m["expires"] + 1)

    def test_tampering(self):
        for path, key in [(None, "signature"), (None, "authorization"), ("manifest", "version"),
                          ("certificate", "key"), ("manifest", "url"), ("manifest", "command")]:
            obj = copy.deepcopy(self.envelope)
            target = obj[path] if path else obj
            target[key] = "0" * 128
            with self.assertRaises(release.ReleaseError):
                release.verify(obj, root=PIN)
        for change in (dict(sequence=True), dict(notes={"ru": ""}), dict(issued=self.m["expires"]),
                       dict(generation=2), dict(expires=self.m["released"] + 40 * 86400)):
            with self.assertRaises(release.ReleaseError):
                release.verify(sign(**change)[0], root=PIN)

    def test_archive_pins_and_code_versions(self):
        files = release.unpack(self.m, self.raw, root=PIN)
        self.assertEqual(self.raw, release.package(files))
        for bad in (self.raw[:-1], bytes(len(self.raw))):
            with self.assertRaises(release.ReleaseError):
                release.unpack(self.m, bad, root=PIN)
        for change in (dict(version="1.0.2"), dict(api=2),
                       dict(files=dict(self.m["files"], **{"main.py": "9"*64}))):
            with self.assertRaises(release.ReleaseError):
                release.unpack(dict(self.m, **change), self.raw, root=PIN)
        with self.assertRaises(release.ReleaseError):
            release.unpack(self.m, self.raw, root="2"*64)

    def test_reject_unsafe_zip_even_with_signed_hash(self):
        files = release.unpack(self.m, self.raw, root=PIN)
        for path, mode in (("../main.py", stat.S_IFREG), ("/main.py", stat.S_IFREG),
                           ("src\\main.py", stat.S_IFREG), (".env", stat.S_IFREG),
                           ("main.py", stat.S_IFLNK)):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                for name, body in sorted(files.items()):
                    entry = zipfile.ZipInfo(path if name == "main.py" else name)
                    entry.external_attr = ((mode if name == "main.py" else stat.S_IFREG) | 0o644) << 16
                    archive.writestr(entry, body)
            data = buf.getvalue()
            m = dict(self.m, size=len(data), sha256=hashlib.sha256(data).hexdigest())
            signed = _signed(self.envelope["certificate"], m)
            with self.assertRaises(release.ReleaseError):
                release.unpack(release.verify(signed, root=PIN), data, root=PIN)

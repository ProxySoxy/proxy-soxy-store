"""Install a signed archive, accept stable in chat, finish a pre-check across a real restart.

Only the HTTP transport and the wait for the next update window are replaced.
The data volume, polling, update worker, approval, signatures, lock, child process,
health gate, offset, notification acknowledgement and version reports are real.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest

from src import launcher, release
from src.config import Config, State, locked
from tests.test_release import PIN, sign


_TRANSPORT = b'''
from pathlib import Path
import queue
import threading
import time

_press = queue.Queue()
_success = threading.Event()
_polls = 0


def request(host, path, body=None, *, key=None, timeout=7):
    global _polls
    from . import updates
    from .release import VERSION
    home = Path.cwd() / ".reseller"
    before = VERSION == "2.2.0"
    state = json.loads((home / "state.json").read_bytes())
    owner = state["owner"]
    if host == TELEGRAM:
        method = path.split("/")[-1]
        if method == "getMe":
            return {"ok": True, "result": {"is_bot": True, "id": state["bot"], "username": "StoreBot"}}
        if method == "getWebhookInfo":
            return {"ok": True, "result": {"url": ""}}
        if method == "sendMessage" and body["chat_id"] == owner:
            if "reply_markup" in body:
                rows = body["reply_markup"]["inline_keyboard"]
                if before and len(rows) == 5:
                    _press.put((1, rows[0][0]["callback_data"]))
                elif before and len(rows) == 2:
                    _press.put((2, rows[0][0]["callback_data"]))
                else:
                    raise AssertionError
                return {"ok": True, "result": {"message_id": 1 if len(rows) == 5 else 2}}
            if not before and VERSION in body["text"]:
                _success.set()
            return {"ok": True, "result": {"message_id": 3}}
        if method == "answerCallbackQuery":
            return {"ok": True, "result": True}
        if method == "answerPreCheckoutQuery" and body == {"ok": True, "pre_checkout_query_id": "once"}:
            (home / "answered").touch(exist_ok=False)
            return {"ok": True, "result": True}
        if method == "getUpdates":
            _polls += 1
            if _polls == 1:
                assert body["offset"] == (100 if before else 103)
                return {"ok": True, "result": []}
            if not before:
                assert _success.wait(5)
                (home / "healthy").touch(exist_ok=False)
                raise KeyboardInterrupt
            if body["offset"] in (100, 101):
                msg, code = _press.get(timeout=5)
                if msg == 2:
                    # Accelerate only the wait between consent and the next check.
                    updates.delay = lambda failures=0: 0
                action = {"callback_query": {"from": {"id": owner, "is_bot": False},
                    "id": str(msg), "data": code,
                    "message": {"chat": {"type": "private", "id": owner}, "message_id": msg}}}
            elif body["offset"] == 102:
                action = {"pre_checkout_query": {"id": "once", "from": {"id": 17},
                    "total_amount": 1, "currency": "XTR", "invoice_payload": "order"}}
            else:
                raise AssertionError
            return {"ok": True, "result": [dict(action, update_id=body["offset"])]}
    if host == PLATFORM and key == state["key"]:
        if path == "/v1/install" and body["owner_id"] == owner:
            return {"verified": True, "status": "active", "store": state["store"]}
        if path == "/v1/notifications/ack" and body == {"id": 99}:
            (home / "acknowledged").touch(exist_ok=False)
            return {"ok": True}
        if path == "/v1/notifications":
            return {"items": []}
        if path == "/v1/precheckout" and body["query_id"] == "once":
            (home / "checked").touch(exist_ok=False)
            # Delay this in-flight result until staging commits. A second poll
            # or new process must not start until this answer is checkpointed.
            for _ in range(500):
                if (home / "launch.json").exists():
                    assert json.loads((home / "launch.json").read_bytes())["pending"]
                    return {"ok": True}
                time.sleep(0.01)
            raise AssertionError
        if path == "/v1/updates":
            if body["kind"] == "archive":
                (home / "downloaded").touch(exist_ok=False)
                return (home / "client.zip").read_bytes()
            assert body["managed"] == "native"
            if body["kind"] == "report" and body["mode"] == "notify":
                return {"ok": True}
            assert body["mode"] == "stable"
            if body["kind"] == "check":
                return {"status": "available", "envelope": json.loads((home / "offer.json").read_bytes())}
            if body["kind"] == "report":
                if not before and body["events"][-1]["status"] == "success":
                    (home / "reported").touch(exist_ok=False)
                return {"ok": True}
    raise AssertionError
'''


@unittest.skipUnless(os.name == "posix", "Supervisor requires a POSIX host")
class Handoff(unittest.TestCase):
    def test_auto_upgrade_and_skipped_releases_from_signed_installs(self):
        src = Path(__file__).resolve().parents[1]
        files = {f: (src / f).read_bytes() for f in release.FILES}
        files["src/api.py"] += _TRANSPORT
        start, archive = sign(files, "2.2.0")
        original = release.unpack(release.verify(start, root=PIN), archive, root=PIN)
        for host, version, seq in (("self", "2.2.1", 2), ("bhost", "2.6.1", 16)):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                for name, body in original.items():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(body)
                self.assertTrue(release.verify_source(root))
                config = Config("913:" + secrets.token_urlsafe(27), 71, host)
                settings = f"INSTALL_SOURCE={host}\n"
                (root / ".env").write_text(settings)
                envelope, package = sign(files, version, sequence=seq)
                with locked(root) as home:
                    state = State(home, config)
                    state.update(store=secrets.token_hex(16), offset=100, ack=99)
                    initial = dict(state.data)
                    (home / "offer.json").write_bytes(release.canonical(envelope))
                    (home / "client.zip").write_bytes(package)
                run = subprocess.run([sys.executable, "-B", "main.py"], cwd=root,
                                     env={"BOT_TOKEN": config.token, "OWNER_ID": str(config.owner)},
                                     capture_output=True, timeout=25)
                self.assertEqual(run.returncode, 0)
                for marker in ("checked", "answered", "acknowledged", "downloaded", "reported", "healthy"):
                    self.assertTrue((home / marker).is_file(), marker)
                result = launcher.result(home)
                self.assertEqual((result["status"], result["previous"], result["version"]),
                                 ("success", "2.2.0", version))
                self.assertEqual(json.loads((home / "state.json").read_bytes()), initial | {"offset": 103, "ack": 0})
                self.assertEqual((root / ".env").read_text(), settings)
                preferences = json.loads((home / "updates.json").read_bytes())
                self.assertEqual(preferences["mode"], "stable")
                self.assertEqual([e["status"] for e in preferences["events"]], ["installing", "success"])
                self.assertTrue(release.verify_source(root))
                self.assertTrue(release.verify_source(home / "releases" / version))

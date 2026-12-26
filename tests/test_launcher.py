"""Ephemeral signed releases executed on a private host, without real accounts."""
import errno
import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import launcher, release, runtime
from src.config import Config, State, locked, save
from tests.test_release import PIN, sign


# Signed synthetic entry points exercise the real process/lock handoff, even on hard exits.
GOOD = b"""
from src import launcher
from src.config import save
import json

def main(home):
    state = json.loads((home / "state.json").read_text())
    state["offset"] += 1
    save(home / "state.json", state)
    launcher.healthy(home)
    return 0
"""
BAD = b"""
import json, os
from src.config import save

def main(home):
    state = json.loads((home / "state.json").read_text())
    state["offset"] += 1
    save(home / "state.json", state)
    os._exit(5)
"""


@unittest.skipUnless(os.name == "posix", "Host supports local process handoff")
class Launcher(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        src = Path(__file__).resolve().parents[1]
        self.files = {name: (src / name).read_bytes() for name in release.FILES}
        envelope, archive = sign(self.files, version="1.0.0")
        original = release.unpack(release.verify(envelope, root=PIN), archive, root=PIN)
        for name in release.FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(original[name])
        config = Config("913:" + secrets.token_urlsafe(27), 71, "bhost")
        self.config = config
        with locked(self.root) as self.home:
            state = State(self.home, config)
            state.update(offset=100, ack=99, store=secrets.token_hex(16))
            self.original = state.data.copy()
            save(self.home / "preferences.json", {"mode": "manual"})
            (self.root / ".env").write_text("INSTALL_SOURCE=bhost\n")
        self.enterContext(patch.object(release, "ROOT_KEY", PIN))
        self.enterContext(patch.object(release, "VERSION", "1.0.0"))
        self.enterContext(patch.object(sys, "argv", ["main.py"]))

    def serve(self, bundle):
        launches = []

        def initial(home):
            launches.append(True)
            if len(launches) == 1:
                launcher.stage(home, *bundle)
            return 0

        with patch.object(runtime, "main", side_effect=initial):
            self.assertEqual(launcher.start(self.root), 0)
        return len(launches)

    def verify_state(self, offset):
        self.assertEqual(json.loads((self.home / "state.json").read_text()), self.original | {"offset": offset})
        self.assertEqual(json.loads((self.home / "preferences.json").read_text()), {"mode": "manual"})
        self.assertEqual((self.root / ".env").read_text(), "INSTALL_SOURCE=bhost\n")
        self.assertFalse(any((self.home / "releases").rglob("state.json")))

    def test_running_update_preserves_store_and_offsets(self):
        self.assertEqual(self.serve(sign(self.files | {"src/runtime.py": GOOD})), 1)
        result = launcher.result(self.home)
        self.assertEqual(result["status"], "success")
        self.assertEqual((result["previous"], result["version"]), ("1.0.0", "1.0.1"))
        self.verify_state(101)
        # A normal restart takes the installed release, without a second notification.
        self.assertEqual(launcher.start(self.root), 0)
        self.assertEqual(launcher.result(self.home), result)
        self.verify_state(102)

    def test_hard_exit_rolls_back_code_only_and_never_retries(self):
        bundle = sign(self.files | {"src/runtime.py": BAD})
        self.assertEqual(self.serve(bundle), 2)
        result = launcher.result(self.home)
        self.assertEqual(result["status"], "rollback")
        self.verify_state(101)
        with self.assertRaisesRegex(launcher.UpdateError, "stale"):
            launcher.stage(self.home, *bundle)
        with patch.object(runtime, "main", return_value=0) as previous:
            self.assertEqual(launcher.start(self.root), 0)
            previous.assert_called_once()
        self.assertEqual(launcher.result(self.home), result)

    def test_healthy_update_can_be_followed_by_another_and_offline_rollback(self):
        good = self.files | {"src/runtime.py": GOOD}
        self.serve(sign(good))
        bundle = sign(good, version="1.1.0", sequence=2)
        real = launcher._spawn

        def next_update(home, folder, fd, args, trial):
            if not trial:
                launcher.stage(home, *bundle)
                return 0
            return real(home, folder, fd, args, trial)

        with patch.object(launcher, "_spawn", side_effect=next_update):
            self.assertEqual(launcher.start(self.root), 0)
        self.assertEqual(launcher.result(self.home)["previous"], "1.0.1")
        self.assertEqual(launcher.result(self.home)["version"], "1.1.0")
        # A changed entry point is never run, even after a successful upgrade.
        (self.home / "releases/1.1.0/main.py").write_text("raise SystemExit(4)")
        self.assertEqual(launcher.start(self.root), 0)
        self.assertEqual(launcher.result(self.home)["status"], "rollback")
        self.assertEqual(launcher._read(self.home)["active"], "1.0.1")
        self.verify_state(103)

    def test_skipped_versions_and_duplicate_click(self):
        bundle = sign(self.files | {"src/runtime.py": GOOD}, "1.7.2", sequence=12)
        launcher.stage(self.home, *bundle)
        with self.assertRaisesRegex(launcher.UpdateError, "busy"):
            launcher.stage(self.home, *bundle)
        self.assertEqual(launcher._read(self.home)["pending"], "1.7.2")
        self.assertIsNone(launcher.result(self.home))

    def test_interrupt_before_and_after_atomic_rename(self):
        bundle = sign(self.files | {"src/runtime.py": GOOD})
        with patch.object(launcher, "_smoke", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                launcher.stage(self.home, *bundle)
        self.assertFalse(launcher._read(self.home)["pending"])
        with patch.object(launcher, "save", side_effect=lambda path, value:
                          save(path, value) if path.name != "launch.json" else sys.exit(4)):
            with self.assertRaises(SystemExit):
                launcher.stage(self.home, *bundle)
        self.assertFalse(launcher._read(self.home)["pending"])
        self.assertEqual(self.serve(bundle), 1)
        self.verify_state(101)

    def test_restart_before_drain_or_health(self):
        for index, trial in enumerate((False, True), 1):
            launcher.stage(self.home, *sign(self.files | {"src/runtime.py": GOOD}, sequence=index))
            record = launcher._read(self.home)
            record["trial"] = trial
            save(self.home / "launch.json", record)
            with patch.object(runtime, "main", return_value=0) as previous:
                self.assertEqual(launcher.start(self.root), 0)
                previous.assert_called_once()
            self.assertEqual(launcher.result(self.home)["status"], "rollback")
            self.assertFalse(launcher._read(self.home)["pending"])
            self.verify_state(100)

    def test_bootstrap_or_requirement_change_needs_hosting_panel(self):
        for name in launcher._FIXED:
            changed = self.files | {name: self.files[name] + b"\n"}
            with self.assertRaisesRegex(launcher.UpdateError, "incompatible"):
                launcher.stage(self.home, *sign(changed))
            self.assertIsNone(launcher.result(self.home))

    def test_rejects_bad_import_before_stopping(self):
        with self.assertRaisesRegex(launcher.UpdateError, "broken"):
            launcher.stage(self.home, *sign(self.files | {"src/runtime.py": b"raise ImportError()"}))
        self.assertFalse(launcher._read(self.home)["pending"])

    def test_write_and_space_probes_and_link_guard(self):
        with patch.object(launcher.shutil, "disk_usage") as disk:
            disk.return_value.free = 1
            with self.assertRaisesRegex(launcher.UpdateError, "storage"):
                launcher.preflight(self.home, 12)
        with patch.object(launcher.tempfile, "TemporaryDirectory", side_effect=PermissionError):
            with self.assertRaisesRegex(launcher.UpdateError, "permissions"):
                launcher.preflight(self.home, 12)
        (self.home / "releases").rmdir()
        (self.home / "releases").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(launcher.UpdateError, "permissions"):
            launcher.preflight(self.home, 12)


    def test_trial_timeout_restores_old_runtime(self):
        stuck = b"import time\ndef main(home):\n    time.sleep(20)\n"
        with patch.object(launcher, "_START_LIMIT", 0):
            self.assertEqual(self.serve(sign(self.files | {"src/runtime.py": stuck})), 2)
        self.assertEqual(launcher.result(self.home)["status"], "rollback")
        self.verify_state(100)

    def test_newer_manual_install_supersedes_selected_release(self):
        self.serve(sign(self.files | {"src/runtime.py": GOOD}))
        with patch.object(release, "VERSION", "1.2.0"), patch.object(runtime, "main", return_value=0) as manual:
            self.assertEqual(launcher.start(self.root), 0)
            manual.assert_called_once()
        self.assertFalse(launcher._read(self.home)["active"])
        self.verify_state(101)

    def test_orphan_cleanup_and_no_bytecode_or_extras(self):
        extra = launcher._versions(self.home) / ".stage-abandoned"
        extra.mkdir(mode=0o700, parents=True)
        (extra / "main.py").write_text("untrusted")
        self.serve(sign(self.files | {"src/runtime.py": GOOD}))
        self.assertFalse(extra.exists())
        folder = self.home / "releases/1.0.1"
        self.assertFalse(list(folder.rglob("*.pyc")))
        (folder / "src/bot.pyc").write_bytes(b"unexpected")
        with patch.object(runtime, "main", return_value=0) as previous:
            self.assertEqual(launcher.start(self.root), 0)
            previous.assert_called_once()
        self.assertEqual(launcher.result(self.home)["status"], "rollback")
        self.verify_state(101)

    def test_disk_quota_at_rollback_uses_reserve(self):
        launcher.stage(self.home, *sign(self.files | {"src/runtime.py": GOOD}))
        reserve = self.home / "releases/.switch-space"
        self.assertGreater(reserve.stat().st_size, 0)
        def quota(path, value):
            if reserve.exists():
                raise OSError(errno.ENOSPC, "quota")
            save(path, value)
        with patch.object(launcher, "save", side_effect=quota):
            launcher._recover(self.home)
        self.assertFalse(reserve.exists())
        self.assertEqual(launcher.result(self.home)["status"], "rollback")
        self.verify_state(100)

    def test_real_runtime_inherits_checkpoint_and_acknowledges_notice_once(self):
        # Replace the transport in a signed fixture, not the bot or its state transitions.
        api = self.files["src/api.py"] + b"""
from pathlib import Path
import threading
_sync = threading.Event()
_polls = 0

def request(host, path, body=None, *, key=None, timeout=7):
    global _polls
    home = Path(__file__).resolve().parents[3]
    state = json.loads((home / "state.json").read_text())
    if host == TELEGRAM:
        if path.endswith("/getMe"):
            return {"ok": True, "result": {"is_bot": True, "id": state["bot"], "username": "StoreBot"}}
        if path.endswith("/getWebhookInfo"):
            return {"ok": True, "result": {"url": ""}}
        if path.endswith("/getUpdates"):
            if not _sync.wait(2):
                raise AssertionError
            _polls += 1
            if _polls == 1 and body["offset"] == 100:
                return {"ok": True, "result": [{"update_id": 100}]}
            if _polls == 2 and body["offset"] == 101:
                (home / "done").touch()
                raise KeyboardInterrupt
        if path.endswith("/sendMessage"):
            return {"ok": True, "result": {"message_id": 1}}
    if host == PLATFORM and key == state["key"]:
        if path == "/v1/install" and body["owner_id"] == state["owner"]:
            return {"verified": True, "status": "active", "store": state["store"]}
        if path == "/v1/notifications/ack" and body == {"id": 99}:
            (home / "acked").touch(exist_ok=False)
            return {"ok": True}
        if path == "/v1/notifications" and not state["ack"]:
            _sync.set()
            return {"items": []}
        if path == "/v1/updates":
            return {"ok": True}
    raise AssertionError
"""
        with patch.dict(os.environ, BOT_TOKEN=self.config.token, OWNER_ID=str(self.config.owner)):
            self.assertEqual(self.serve(sign(self.files | {"src/api.py": api})), 1)
        self.assertTrue((self.home / "done").exists() and (self.home / "acked").exists())
        self.assertEqual(launcher.result(self.home)["status"], "success")
        self.original["ack"] = 0
        self.verify_state(101)

    def test_local_edit_during_staging_and_after_first_switch(self):
        bundle = sign(self.files | {"src/runtime.py": GOOD})
        source = self.root / "src/custom.py"
        with patch.object(launcher, "_smoke", side_effect=lambda folder: source.write_text("custom = 1")):
            with self.assertRaisesRegex(launcher.UpdateError, "modified"):
                launcher.stage(self.home, *bundle)
        self.assertEqual(source.read_text(), "custom = 1")
        self.assertFalse(launcher._read(self.home)["pending"])
        source.unlink()
        self.serve(bundle)
        active = self.home / "releases/1.0.1/src/api.py"
        active.write_text("custom = 2")
        with self.assertRaisesRegex(launcher.UpdateError, "modified"):
            launcher.stage(self.home, *sign(self.files, version="1.0.2", sequence=2))
        self.assertEqual(active.read_text(), "custom = 2")
        self.assertEqual(launcher._read(self.home)["active"], "1.0.1")

    def test_docker_executes_image_and_preserves_volume(self):
        self.serve(sign(self.files | {"src/runtime.py": GOOD}))
        original = (self.home / "launch.json").read_bytes()
        with patch.dict(os.environ, SOXY_UPDATE_MANAGED="docker"), \
                patch.object(runtime, "main", return_value=0) as image:
            self.assertEqual(launcher.start(self.root), 0)
            image.assert_called_once_with()
        self.assertEqual((self.home / "launch.json").read_bytes(), original)
        self.verify_state(101)

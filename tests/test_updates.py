"""Offline tests of the real owner worker. No network or persistent test keys."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src import updates, release, launcher
from src.bot import Bot
from src.api import RemoteError, Shop
from tests.test_release import PIN, sign


class Updates(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(updates, "VERSION", "1.0.0"))
        self.enterContext(patch.object(release,"ROOT_KEY", PIN))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root
        original, archive = sign(version="1.0.0")
        for name, body in release.unpack(release.verify(original), archive).items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(body)
        with launcher.locked(root) as home:
            self.home = home
        self.api = Mock()
        self.api.config.owner = 101
        state = Mock()
        state.path = self.home / "state.json"
        state.data = dict(owner=101, store="a"*32, key="b"*64)
        self.bot = Bot(self.api,state)
        self.bot.shop = Shop("a"*32,True,True,"Market","")
        self.sent = []
        self.bot.send = self.send
        self.ctrl = self.bot.updater
        self.ctrl.load()
        self.env, self.raw = sign()
        self.api.updates.side_effect = self.exchange

    def send(self,uid,message,rows):
        self.assertEqual(uid,101)
        self.sent.append((message,rows))
        return {"message_id":len(self.sent)}

    def exchange(self,payload):
        if payload["kind"]=="archive":
            return self.raw
        if payload["kind"]=="intent":
            return {"action":"mode","param":"patch"}
        return dict(status="available",envelope=self.env)

    def test_manual_release_follows_owner_language_and_cannot_install(self):
        with patch.object(release, "ROOT_KEY", ""), patch.object(launcher, "stage") as stage:
            self.ctrl.load()
            self.ctrl.handle("sync", None, "")
            self.assertFalse(self.sent)
            self.api.updates.assert_called_once()
            self.assertEqual(self.api.updates.call_args.args[0]["kind"], "check")
            self.assertEqual(self.api.updates.call_args.args[0]["mode"], "manual")
            self.assertIsNone(self.ctrl.offer)
            self.api.updates.reset_mock()
            for en, phrase in ((True, "Update manually"), (False, "Обновляйте вручную")):
                msg = dict(chat=dict(type="private", id=101), text="/update",
                           **{"from": {"id": 101, "language_code": "en" if en else "ru"}})
                self.bot.command(msg)
                self.ctrl.handle(*self.ctrl.jobs.get_nowait())
                text, rows = self.sent[-1]
                self.assertIn(phrase, text)
                self.assertIn(updates.VERSION, text)
                self.assertIn("SHA256SUMS", text)
                self.assertIn(".reseller/", text)
                self.assertFalse(rows)
            self.ctrl.handle("install", False, "1.0.1")
            self.ctrl.handle("save", True, "patch")
            self.assertNotEqual(self.ctrl.settings["mode"], "patch")
            self.api.updates.assert_not_called()
            stage.assert_not_called()

    def test_owner_identity_callback_binding_and_duplicate(self):
        msg = dict(chat=dict(type="private",id=101),text="/update",**{"from":{"id":101}})
        for change in ({"from":{"id":102}},{"chat":{"id":101,"type":"group"}},{"forward_origin":{}}):
            self.bot.command(msg|change)
        self.assertTrue(self.ctrl.jobs.empty())
        self.bot.command(msg)
        self.ctrl.handle(*self.ctrl.jobs.get_nowait())
        self.assertIn("1.0.1",self.sent[0][0])
        key = self.sent[0][1][0][0]["callback_data"]
        cb = {"id":"q","from":msg["from"],"message":dict(msg,message_id=1),"data":key}
        self.bot.callback(cb|{"from":{"id":102}})
        self.assertTrue(self.ctrl.jobs.empty())
        self.bot.callback(cb)
        self.ctrl.handle(*self.ctrl.jobs.get_nowait())
        self.assertIn("Установить",self.sent[-1][0])
        cb.update(message=dict(msg,message_id=2),data=self.sent[-1][1][0][0]["callback_data"])
        self.bot.callback(cb)
        self.bot.callback(cb)
        with patch.object(launcher,"stage") as stage:
            self.ctrl.handle(*self.ctrl.jobs.get_nowait())
            stage.assert_called_once()
            self.assertTrue(self.bot.stop.is_set())
            self.assertEqual(self.ctrl.jobs.get_nowait()[0],"menu")

    def test_intent_never_grants_automatic_consent(self):
        self.ctrl.handle("intent",True,"c"*32)
        self.assertEqual(self.ctrl.settings["mode"],"notify")
        self.assertIn("automatically",self.sent[-1][0])
        self.ctrl.handle("save",True,"manual")
        other = updates.Updates(self.bot)
        other.load()
        self.assertEqual(other.settings["mode"],"manual")
        self.bot.shop = Shop("a"*32,False,False,"Market","")
        other.queue("menu")
        self.assertTrue(other.jobs.empty())

    def test_silent_checks_in_manual_mode(self):
        self.ctrl.store(mode="manual")
        self.bot.connected.set()
        self.ctrl.next = 0
        with patch.object(self.ctrl.jobs,"get",side_effect=lambda **kw:self.bot.stop.set() or
                          (_ for _ in ()).throw(updates.Empty())):
            self.ctrl.run()
        self.api.updates.assert_not_called()

    def test_one_notice_across_restart_and_explicit_reminder(self):
        self.ctrl.check(False)
        other = updates.Updates(self.bot)
        other.load()
        other.check(False)
        self.assertEqual(len(self.sent),1)
        other.handle("later",False,"1.0.1")
        other.store(remind=1)
        other.check(False)
        self.assertEqual(len(self.sent),3)
        info = json.loads(other.file.read_bytes())
        self.assertNotIn(self.bot.state.data["key"],json.dumps(info))

    def test_patch_only_never_auto_major_or_minor(self):
        self.ctrl.store(mode="patch")
        with patch.object(launcher,"stage") as stage:
            self.ctrl.check(False)
            stage.assert_called_once()
        self.assertFalse(updates.patch("1.1.0"))
        self.assertFalse(updates.patch("2.0.0"))
        self.assertTrue(updates.patch("1.0.7"))

    def test_newer_signed_metadata_blocks_replay_and_same_version_revocation(self):
        initial = self.env
        self.env = sign(sequence=2,revoked=["1.0.1"])[0]
        self.ctrl.fetch()
        self.assertIsNone(self.ctrl.offer)
        self.env = initial
        with self.assertRaises(release.ReleaseError):
            self.ctrl.fetch()
        self.env = sign(sequence=3)[0]
        self.ctrl.fetch()
        self.assertIsNone(self.ctrl.offer)

    def test_interruption_download_and_permissions(self):
        with patch.object(launcher,"stage") as stage:
            self.api.updates.side_effect = RemoteError("Proxy Soxy")
            self.ctrl.install("1.0.1")
            self.api.updates.side_effect = self.exchange
            with patch.object(launcher,"preflight",side_effect=launcher.UpdateError("permissions")):
                self.ctrl.install("1.0.1")
            stage.assert_not_called()
        self.assertIn(".reseller",self.sent[-1][0])
        self.assertFalse(self.bot.stop.is_set())

    def test_pause_between_archive_and_commit(self):
        self.api.updates.side_effect = [dict(status="available",envelope=self.env),self.raw,{"ok":True},
                                        dict(status="paused",envelope=self.env), {"ok":True}]
        with patch.object(launcher,"stage") as stage:
            self.ctrl.install("1.0.1")
            stage.assert_not_called()

    def test_rollback_notification_exactly_once(self):
        with patch.object(launcher,"result",return_value=dict(id="a"*32,status="rollback",version="1.0.1")):
            self.ctrl.finish()
            self.ctrl.finish()
        self.assertEqual(len(self.sent),1)
        self.assertIn("Восстановлена",self.sent[0][0])
        self.assertEqual(self.ctrl.settings["attempt"],"1.0.1")

    def test_owner_opt_in_and_distributed_interval(self):
        for limit in (0, 600):
            with patch.object(updates.secrets, "randbelow", return_value=limit) as jitter:
                self.assertEqual(updates.delay(), 300 + limit)
                jitter.assert_called_once_with(601)
        self.ctrl.welcome()
        self.ctrl.welcome()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.sent[0][1]), 5)  # Four modes and a dashboard link.
        self.assertEqual(self.ctrl.settings["mode"], "notify")
        self.ctrl.handle("mode", True, "stable")
        self.assertIn("automatically", self.sent[-1][0])
        self.assertEqual(self.ctrl.settings["mode"], "notify")
        self.ctrl.handle("save", True, "stable")
        self.ctrl.load()
        self.assertEqual(self.ctrl.settings["mode"], "stable")
        self.ctrl.welcome()
        self.assertEqual(len(self.sent), 3)
        self.bot.state.data["key"] = "e"*64
        self.ctrl.load()
        self.assertEqual(self.ctrl.settings["mode"], "notify")
        self.assertFalse(self.ctrl.settings.get("prompted"))

    def test_stable_and_patch_never_apply_incompatible_versions(self):
        self.ctrl.store(mode="stable")
        self.env, self.raw = sign(version="2.0.0")
        with patch.object(launcher, "stage") as stage:
            self.ctrl.check(False)
            self.env, self.raw = sign(version="2.0.1", minimum="2.0.0", sequence=2)
            self.ctrl.check(False)
            stage.assert_not_called()
        self.assertTrue(updates.eligible("stable", "1.5.8"))
        self.assertFalse(updates.eligible("patch", "1.5.8"))
        self.assertFalse(updates.eligible("manual", "1.0.1"))
        self.assertFalse(updates.eligible("notify", "1.0.1"))
        self.assertFalse(updates.eligible("stable", "1.0.0"))
        self.assertFalse(self.bot.stop.is_set())

    def test_network_loss_and_bad_bytes_retry_after_recovery(self):
        self.ctrl.store(mode="stable")
        valid = dict(status="available", envelope=self.env)
        for failure in (RemoteError("Proxy Soxy", 503), self.raw[:-1]):
            self.api.updates.side_effect = [valid, valid, failure, {"ok": True}]
            self.ctrl.check(False)
            self.assertFalse(self.bot.stop.is_set())
            self.assertFalse(self.ctrl.settings.get("attempt"))
            self.assertFalse(self.sent)
        self.assertEqual([e["code"] for e in self.ctrl.settings["events"]], ["network", "invalid"])
        self.api.updates.side_effect = self.exchange
        with patch.object(launcher, "stage") as stage:
            self.ctrl.check(False)
            stage.assert_called_once()
        self.assertTrue(self.bot.restarting)

    def test_invalid_signature_and_outage_keep_store_running(self):
        self.ctrl.store(mode="stable")
        invalid = dict(self.env, signature="0" * 128)
        self.api.updates.side_effect = [RemoteError("Proxy Soxy"), dict(status="available", envelope=invalid)]
        with patch.object(launcher, "stage") as stage:
            for exc in (RemoteError, release.ReleaseError):
                with self.assertRaises(exc):
                    self.ctrl.check(False)
                self.assertFalse(self.bot.stop.is_set())
                self.assertIsNone(self.ctrl.offer)
            stage.assert_not_called()
        self.assertEqual(self.ctrl.settings["sequence"], 0)

    def test_modified_source_blocks_auto_and_manual_overwrite(self):
        self.ctrl.store(mode="stable")
        custom = self.root / "src/bot.py"
        body = custom.read_bytes() + b"\n# Custom integrations\n"
        custom.write_bytes(body)
        self.ctrl.check(False)
        self.assertEqual(self.ctrl.managed, "modified")
        self.assertEqual(self.ctrl.settings["mode"], "notify")
        self.assertIn("вручную", self.sent[-1][0])
        self.assertNotIn("Обновить сейчас", str(self.sent[-1][1]))
        self.ctrl.handle("install", False, "1.0.1")
        self.assertTrue(all(call.args[0]["kind"] == "check" for call in self.api.updates.call_args_list))
        with self.assertRaisesRegex(launcher.UpdateError, "modified"):
            launcher.stage(self.home, self.env, self.raw)
        self.assertEqual(custom.read_bytes(), body)
        self.assertFalse(self.bot.stop.is_set())

    def test_hosting_without_write_access_and_docker_use_manual_instructions(self):
        with patch.object(launcher, "preflight", side_effect=launcher.UpdateError("permissions")):
            self.ctrl.handle("mode", True, "stable")
            self.assertIn("hosting panel", self.sent[-1][0])
            self.assertEqual(self.ctrl.managed, "restricted")
        with patch.dict(os.environ, SOXY_UPDATE_MANAGED="docker"):
            self.ctrl.handle("save", True, "stable")
            self.ctrl.check(False)
            self.assertIn("Docker", self.sent[-1][0])
            self.assertEqual(self.ctrl.managed, "docker")
            self.assertEqual(self.ctrl.settings["mode"], "notify")
            self.assertEqual(self.api.updates.call_args.args[0]["managed"], "docker")
            with self.assertRaisesRegex(launcher.UpdateError, "docker"):
                launcher.stage(self.home, self.env, self.raw)
            self.assertFalse(self.bot.stop.is_set())

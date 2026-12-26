"""Offline tests of the real owner worker. No network or persistent test keys."""
import json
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
        self.api = Mock()
        self.api.config.owner = 101
        state = Mock()
        state.path = root / "state.json"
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
        self.api.updates.side_effect = [dict(status="available",envelope=self.env),self.raw,
                                        dict(status="paused",envelope=self.env)]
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

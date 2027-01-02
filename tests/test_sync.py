import imaplib
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import Mock, patch

from core import storage, sync, document_processor, scheduled_sync, config
from core.classifier import classify_message
from core.yahoo_imap import YahooImapClient, MAILBOX
from test_imap_status import FakeImap


class SyncTests(unittest.TestCase):
    account = "a@example.org"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for name, value in (("DATA_DIR", root), ("DB_PATH", root / "test.db")):
            patcher = patch.object(storage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        storage.init_db()
        self.imap = FakeImap()
        self.client = YahooImapClient(self.account, "test")
        self.client.connection = self.imap
        self.client.uidvalidity = "777"
        self.client.connect = Mock()
        self.client.close = Mock()
        self.client.search_all_uids = Mock(return_value=[1])
        self.client.search_uids_after = Mock(return_value=[2])
        self.client.search_unseen_uids = Mock(return_value=[1, 2])
        self.client.set_seen = Mock()
        patcher = patch.object(sync, "YahooImapClient", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cycle(self, **options):
        return sync.synchronize_and_process_documents(self.account, "test", 10, **options)

    def test_logout_resumes_current_uid_and_preserves_readonly(self):
        self.cycle()
        self.client.search_uids_after.return_value = [2, 3]
        original = self.client.fetch_message
        with patch.object(self.client, "fetch_message", side_effect=[
            imaplib.IMAP4.abort("IMAP4rev1 Server logging out"), original(2), original(3)
        ]) as fetch:
            result = self.cycle(manage_read_status=False)
        self.assertEqual(result[:2], (2, 0))
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [2, 2, 3])
        self.client.connect.assert_called_with(readonly=True)
        self.client.set_seen.assert_not_called()
        self.assertFalse(storage.get_sync_state(self.account)["last_error"])

    def test_repeated_logout_keeps_tail_and_does_not_fail_every_uid(self):
        self.cycle()
        self.client.search_uids_after.return_value = list(range(2, 223))
        original = self.client.fetch_message

        def disconnect(uid):
            if uid == 3:
                raise imaplib.IMAP4.abort("IMAP4rev1 Server logging out")
            return original(uid)

        with patch.object(self.client, "fetch_message", side_effect=disconnect) as fetch:
            with self.assertRaises(sync.SyncDisconnected):
                self.cycle()
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [2, 3, 3])
        state = storage.get_sync_state(self.account)
        self.assertEqual(state["failed_uids"], list(range(3, 223)))
        self.assertEqual(state["last_uid"], 222)
        self.assertIn("Yahoo", state["last_error"])
        self.client.set_seen.assert_called_once_with(2, is_read=False)

    def test_legacy_queue_of_221_skips_111_finished_and_retries_remaining_110(self):
        retries = list(range(1, 222))
        storage.save_sync_state(self.account, MAILBOX, "777", 221, retries, baseline_uid=0)
        sample = self.client.fetch_message(1)
        for uid in retries[:111]:
            storage.save_message(dict(sample, uid=uid, read_policy_applied=1))
        self.client.search_uids_after.return_value = [222]
        self.client.search_existing_uids = Mock(return_value=set(retries[111:]))
        with patch.object(self.client, "fetch_message", wraps=self.client.fetch_message) as fetch:
            result = self.cycle()
        self.assertEqual(result[:2], (111, 0))
        self.client.search_existing_uids.assert_called_once_with(retries[111:])
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [222] + retries[111:])
        self.assertEqual([c.args[0] for c in self.client.set_seen.call_args_list], [222] + retries[111:])
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [])
        self.assertEqual(storage.count_messages(), 222)

    def test_unknown_search_result_keeps_queue_and_confirmed_missing_uid_is_skipped(self):
        storage.save_sync_state(self.account, MAILBOX, "777", 3, [2, 3], baseline_uid=1)
        self.client.search_uids_after.return_value = []
        with patch.object(self.imap, "uid", return_value=("OK", [None])):
            with self.assertRaises(RuntimeError):
                self.cycle()
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [2, 3])
        original = self.imap.uid

        def search(command, *args):
            if command == "SEARCH":
                return "OK", [b"3"]
            return original(command, *args)

        with patch.object(self.imap, "uid", side_effect=search):
            self.assertEqual(self.cycle()[:2], (1, 0))
        self.client.set_seen.assert_called_once_with(3, is_read=False)
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [])

    def test_reconnect_stops_if_folder_identity_changed(self):
        self.cycle()

        versions = iter(["777", "999"])

        def connect(**kwargs):
            self.client.uidvalidity = next(versions)

        self.client.connect.side_effect = connect
        with patch.object(self.client, "fetch_message", side_effect=ConnectionResetError()) as fetch:
            with self.assertRaisesRegex(sync.SyncDisconnected, "INBOX"):
                self.cycle()
        self.assertEqual(fetch.call_count, 1)
        self.client.set_seen.assert_not_called()
        state = storage.get_sync_state(self.account)
        self.assertEqual((state["uidvalidity"], state["failed_uids"]), ("777", [2]))

    def test_logout_at_unseen_reopens_without_repeating_store(self):
        self.cycle()
        self.client.search_unseen_uids.side_effect = [imaplib.IMAP4.abort("EOF"), [2]]
        self.assertEqual(self.cycle()[1], 0)
        self.client.set_seen.assert_called_once_with(2, is_read=False)
        self.assertEqual(storage.get_metrics(self.account)["yahoo_unread"], 1)

    def test_legacy_logout_text(self):
        message = sync.sync_error_message("IMAP4rev1 Server logging out")
        self.assertIn("Yahoo", message)
        self.assertIn("fila", message)
        self.assertEqual(sync.sync_error_message("Falha no login"), "Falha no login")

    def test_logout_during_attachment_fetch_keeps_document_queue(self):
        storage.save_sync_state(self.account, MAILBOX, "777", 1, [])
        storage.save_message(dict(self.client.fetch_message(1), has_attachment=1))
        with patch.object(document_processor, "YahooImapClient") as imap:
            imap.return_value.username = self.account
            imap.return_value.uidvalidity = "777"
            imap.return_value.fetch_full_message.side_effect = imaplib.IMAP4.abort("EOF")
            with self.assertRaises(imaplib.IMAP4.abort):
                document_processor.process_pending_attachments(self.account, "test")
        self.assertEqual(len(storage.get_attachment_queue(self.account, MAILBOX)), 1)
        self.assertEqual(storage.get_metrics(self.account)["attachment_errors"], 0)

    def test_unexpected_uid_never_removes_pending_message(self):
        storage.save_sync_state(self.account, MAILBOX, "777", 3, [2], baseline_uid=1)
        self.client.search_uids_after.return_value = []
        with patch.object(self.imap, "uid", return_value=("OK", [b"341"])):
            with self.assertRaisesRegex(RuntimeError, "fila"):
                self.cycle()
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [2])
        self.client.set_seen.assert_not_called()

    def test_failed_body_preserves_flags_and_retries(self):
        self.cycle()
        original = self.imap.uid

        def fail_body(command, *args):
            if "BODY.PEEK[TEXT]" in str(args):
                return "NO", []
            return original(command, *args)

        with patch.object(self.imap, "uid", side_effect=fail_body):
            self.assertEqual(self.cycle()[1], 1)
        self.client.set_seen.assert_not_called()
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [2])
        self.client.search_uids_after.return_value = []
        self.assertEqual(self.cycle()[1], 0)
        self.client.set_seen.assert_called_once_with(2, is_read=False)
        self.assertEqual(storage.get_sync_state(self.account)["failed_uids"], [])

    def test_missing_literal_and_empty_body(self):
        header = ("OK", [(b"RFC822.SIZE 200", b"Subject: teste\r\n\r\n")])
        for response in ([None], [(b"BODY[TEXT]", b"")], [(b"BODY[TEXT]", b"abc")]):
            with patch.object(self.imap, "uid", side_effect=[header, ("OK", response)]):
                with self.assertRaises(RuntimeError):
                    self.client.fetch_message(1)

    def test_empty_preview_goes_to_review(self):
        self.cycle()
        with patch.object(self.imap, "uid", side_effect=[
            ("OK", [(b"header", b"Subject: teste\r\n\r\n")]), ("OK", [(b"body", b"")])
        ]):
            self.assertEqual(self.cycle()[1], 0)
        self.client.set_seen.assert_not_called()
        rows = storage.list_messages(account=self.account, unread_only=True, review_only=True)
        self.assertEqual([row["uid"] for row in rows], [2])
        storage.complete_review(rows[0]["id"], True)
        self.assertEqual(storage.get_metrics(self.account)["missed_important"], 1)
        self.assertEqual(storage.list_messages(review_only=True), [])

    def test_first_unseen_failure_keeps_baseline_and_new_policy(self):
        self.client.search_unseen_uids.side_effect = RuntimeError("UNSEEN")
        with self.assertRaisesRegex(RuntimeError, "UNSEEN"):
            self.cycle()
        state = storage.get_sync_state(self.account)
        self.assertEqual(state["baseline_uid"], 1)
        self.assertIsNone(state["last_success"])
        self.assertIn("UNSEEN", state["last_error"])
        self.client.search_unseen_uids.side_effect = None
        self.cycle()
        self.client.set_seen.assert_called_once_with(2, is_read=False)
        self.assertTrue(storage.get_sync_state(self.account)["last_success"])
        self.assertIsNone(self.cycle(interval_minutes=15))

    def test_truncated_preview_preserves_existing_read_flag(self):
        self.cycle()
        with patch.object(self.imap, "uid", side_effect=[
            ("OK", [(b"header", b"Subject: teste\r\n\r\n")]),
            ("OK", [(b"body", b"a" * 5000)]),
        ]):
            self.assertEqual(self.cycle()[1], 0)
        self.client.set_seen.assert_not_called()
        self.assertEqual(storage.get_metrics(self.account)["review"], 1)
        self.assertIn("limite", storage.list_messages(review_only=True)[0]["review_reason"])

    def test_scheduled_sync_honors_interval_and_preferences(self):
        settings = dict(config.DEFAULTS, email=self.account, auto_manage_read_status=False)
        with patch.object(scheduled_sync, "load_config", return_value=settings), patch.object(
            scheduled_sync, "get_saved_password", return_value="test"
        ):
            settings["auto_sync_enabled"] = False
            self.assertEqual(scheduled_sync.main(), 0)
            self.client.connect.assert_not_called()
            settings["auto_sync_enabled"] = True
            self.assertEqual(scheduled_sync.main(), 0)
            self.assertEqual(scheduled_sync.main(), 0)
            self.client.connect.assert_called_once_with(readonly=True)
            self.client.set_seen.assert_not_called()

    def test_interrupted_initial_import_keeps_remaining_uids(self):
        self.client.search_all_uids.return_value = [1, 2, 3]
        with patch.object(self.client, "fetch_message", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.cycle()
        state = storage.get_sync_state(self.account)
        self.assertEqual(state["failed_uids"], [1, 2, 3])
        self.client.search_uids_after.return_value = [4]
        self.assertEqual(self.cycle()[0], 4)
        self.client.set_seen.assert_called_once_with(4, is_read=False)

    def test_unknown_folder_version_stops_connection(self):
        client = YahooImapClient(self.account, "test")
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=self.imap), patch.object(
            self.imap, "response", return_value=("UIDVALIDITY", [None])
        ):
            with self.assertRaisesRegex(RuntimeError, "UIDVALIDITY"):
                client.connect()

    def test_scheduler_skips_busy_account_and_checks_interval_before_password(self):
        settings = dict(config.DEFAULTS, email=self.account, auto_sync_enabled=True)
        with patch.object(scheduled_sync, "load_config", return_value=settings), patch.object(
            scheduled_sync, "get_saved_password", return_value="test"
        ) as password:
            with sync.sync_lock(self.account):
                self.assertEqual(scheduled_sync.main(), 0)
            self.client.connect.assert_not_called()
            self.assertIsNone(storage.get_sync_state(self.account))
            self.cycle()
            password.reset_mock()
            self.assertEqual(scheduled_sync.main(), 0)
            password.assert_not_called()

    def test_automatic_overlap_skips_cycle_and_preserves_last_result(self):
        storage.save_sync_state(self.account, MAILBOX, "777", 1, [])
        storage.record_sync_result(self.account, MAILBOX, "Falha anterior")
        before = storage.get_sync_state(self.account)
        with sync.sync_lock(self.account):
            self.assertIsNone(self.cycle(interval_minutes=15))
            self.assertEqual(storage.get_sync_state(self.account), before)
            self.client.connect.assert_not_called()
            with self.assertRaises(sync.SyncBusy):
                sync.process_documents(self.account, "test")
        self.assertEqual(self.cycle()[1], 0)
        self.assertFalse(storage.get_sync_state(self.account)["last_error"])

    def test_lock_prevents_overlap_and_releases(self):
        with sync.sync_lock(self.account):
            with self.assertRaises(sync.SyncBusy):
                self.cycle()
        self.cycle()

    def test_read_full_text_checks_identity_and_keeps_long_text(self):
        message = self.client.fetch_message(1)
        with patch.object(self.client, "fetch_full_message", return_value=b"Subject: teste\r\n\r\n" + b"A" * 5100) as fetch:
            for change in ({"account": "b@example.org"}, {"mailbox": "archive"}, {"uidvalidity": "old"}):
                with self.assertRaises(RuntimeError):
                    self.client.fetch_message_text(dict(message, **change))
            fetch.assert_not_called()
            self.assertEqual(len(self.client.fetch_message_text(message)), 5100)
            fetch.assert_called_once_with(1)

    def test_store_is_not_repeated_after_mirror_failure(self):
        self.cycle()
        self.client.search_unseen_uids.side_effect = RuntimeError("UNSEEN")
        with self.assertRaises(RuntimeError):
            self.cycle()
        self.client.search_unseen_uids.side_effect = None
        self.client.search_uids_after.return_value = []
        self.cycle()
        self.client.set_seen.assert_called_once_with(2, is_read=False)

    def test_confirmed_store_survives_local_mirror_error(self):
        self.cycle()
        with patch.object(sync, "update_yahoo_read_status", side_effect=[RuntimeError("espelho"), None]):
            self.assertEqual(self.cycle()[1], 1)
        self.client.search_uids_after.return_value = []
        self.assertEqual(self.cycle()[1], 0)
        self.client.set_seen.assert_called_once_with(2, is_read=False)

    def test_attachment_queue_rejects_mismatched_credentials(self):
        storage.save_sync_state(self.account, MAILBOX, self.client.uidvalidity, 1, [])
        message = self.client.fetch_message(1)
        storage.save_message(dict(message, has_attachment=1))
        with patch.object(document_processor, "YahooImapClient") as imap:
            imap.return_value.username = "other@example.org"
            imap.return_value.uidvalidity = self.client.uidvalidity
            processed, saved, errors = document_processor.process_pending_attachments(self.account, "test")
            self.assertEqual((processed, saved), (0, 0))
            self.assertTrue(errors)
            imap.return_value.fetch_full_message.assert_not_called()
        self.assertEqual(storage.reset_failed_attachment_processing("other@example.org", MAILBOX), 0)
        self.assertEqual(storage.reset_failed_attachment_processing(self.account, MAILBOX), 1)

    def test_xml_is_saved_only_for_active_account_with_identical_uids(self):
        other = "b@example.org"
        message = self.client.fetch_message(1)
        for account in (self.account, other):
            storage.save_sync_state(account, MAILBOX, self.client.uidvalidity, 1, [])
            storage.save_message(dict(message, account=account, has_attachment=1))
        email = EmailMessage()
        email.set_content("Teste")
        email.add_attachment(
            b"<doc>Conta B</doc>", maintype="application", subtype="xml", filename="B.xml"
        )
        with patch.object(document_processor, "DATA_DIR", storage.DATA_DIR), patch.object(
            document_processor, "YahooImapClient"
        ) as imap:
            imap.return_value.username = other
            imap.return_value.uidvalidity = self.client.uidvalidity
            imap.return_value.fetch_full_message.return_value = email.as_bytes()
            self.assertEqual(document_processor.process_pending_attachments(other, "test"), (1, 1, []))
            self.assertEqual(storage.list_attachments(account=self.account), [])
            self.assertEqual(storage.get_metrics(self.account)["documents"], 0)
            self.assertEqual(storage.get_metrics(other)["documents"], 1)
            files = storage.list_attachments("B.xml", "xml", account=other)
            self.assertEqual(len(files), 1)
            row = storage.get_message(files[0]["message_db_id"])
            self.assertEqual(row["account"], other)
            self.assertEqual((storage.DATA_DIR / files[0]["stored_path"]).read_bytes(), b"<doc>Conta B</doc>")

    def test_scope_and_pagination(self):
        other = "b@example.org"
        for address in (self.account, other):
            storage.save_sync_state(address, MAILBOX, "777", 1, [])
            for uid in range(1, 4):
                message = self.client.fetch_message(uid)
                storage.save_message(dict(message, account=address, has_attachment=1))
            storage.save_message(dict(message, account=address, uidvalidity="old", has_attachment=1))
        self.assertEqual(storage.get_metrics(self.account)["total"], 3)
        self.assertEqual(storage.get_metrics(other)["unprocessed_attachments"], 3)
        first = storage.list_messages(account=other, limit=2)
        second = storage.list_messages(account=other, limit=2, offset=2)
        self.assertEqual([m["uid"] for m in first + second], [3, 2, 1])
        with patch.object(document_processor, "YahooImapClient") as imap:
            imap.return_value.username = other
            imap.return_value.uidvalidity = "777"
            imap.return_value.fetch_full_message.return_value = b"Subject: teste\r\n\r\n"
            with patch.object(document_processor, "process_raw_message", return_value=[]) as process:
                self.assertEqual(document_processor.process_pending_attachments(other, "test")[0], 3)
                self.assertEqual({c.args[1] for c in process.call_args_list}, {m["id"] for m in first + second})
        self.assertEqual(len(storage.get_attachment_queue(self.account, MAILBOX)), 3)
        self.assertEqual(storage.get_attachment_queue(other, MAILBOX), [])

    def test_payment_and_word_boundaries(self):
        self.assertEqual(classify_message("Favor pagar hoje", "", "").priority, "Alta")
        self.assertEqual(classify_message("Favor pagar", "", "").priority, "Atenção")
        self.assertEqual(classify_message("Notas de vendas", "", "").category, "Outros")
        self.assertEqual(classify_message("Guia DAS", "", "").category, "Fiscal e contábil")

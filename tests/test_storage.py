import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class StorageTests(unittest.TestCase):
    def test_message_insert_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("core.storage.DATA_DIR", Path(tmp)), patch("core.storage.DB_PATH", Path(tmp) / "test.db"):
                from core import storage
                storage.init_db()
                row = {
                    "account": "conta@yahoo.com.br", "mailbox": "INBOX", "uidvalidity": "1", "uid": 10,
                    "message_id": "<abc@example.com>", "subject": "Boleto", "sender_name": "Fornecedor",
                    "sender_email": "a@b.com", "received_at": "2026-01-01T10:00:00-03:00",
                    "snippet": "Vence amanhã", "category": "Financeiro", "priority": "Atenção",
                    "reason": "Teste", "suggested_action": "Conferir", "has_attachment": 0, "size_bytes": 100,
                }
                storage.save_message(row)
                self.assertEqual(storage.count_messages(), 1)
                found = storage.list_messages(search="Boleto")
                self.assertEqual(found[0]["subject"], "Boleto")
                self.assertEqual(found[0]["status"], "Sem pendência")
                self.assertEqual(storage.get_metrics()["pending"], 0)
                storage.update_status(found[0]["id"], "Pendente")
                self.assertEqual(storage.get_metrics()["pending"], 1)
                storage.update_status(found[0]["id"], "Resolvido")
                self.assertEqual(storage.get_message(found[0]["id"])["status"], "Resolvido")
                storage.update_yahoo_read_status(found[0]["id"], "Não lido")
                saved = storage.get_message(found[0]["id"])
                self.assertEqual(saved["yahoo_read_status"], "Não lido")
                self.assertTrue(saved["yahoo_status_updated_at"])
                candidates = storage.get_messages_for_yahoo_status_sync("conta@yahoo.com.br", "INBOX", "1")
                self.assertEqual(len(candidates), 1)
                self.assertEqual(candidates[0]["uid"], 10)
                self.assertTrue(storage.is_read_policy_applied(found[0]["id"]))

    def test_read_policy_pending_is_persisted_once_and_not_reset_by_upsert(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("core.storage.DATA_DIR", Path(tmp)), patch("core.storage.DB_PATH", Path(tmp) / "test.db"):
                from core import storage
                storage.init_db()
                row = {
                    "account": "conta@yahoo.com.br", "mailbox": "INBOX", "uidvalidity": "2", "uid": 101,
                    "message_id": "<new@example.com>", "subject": "Novo", "sender_name": "Fornecedor",
                    "sender_email": "f@example.com", "received_at": "2026-11-14T10:00:00-03:00",
                    "snippet": "Mensagem nova", "category": "Financeiro", "priority": "Alta",
                    "reason": "Teste", "suggested_action": "Conferir", "has_attachment": 0, "size_bytes": 100,
                    "read_policy_applied": 0,
                }
                message_id = storage.save_message(row)
                self.assertFalse(storage.is_read_policy_applied(message_id))
                storage.mark_read_policy_applied(message_id)
                self.assertTrue(storage.is_read_policy_applied(message_id))
                # Uma sincronização/releitura do mesmo UID não pode reabrir a política.
                storage.save_message({**row, "subject": "Novo - atualizado", "read_policy_applied": 0})
                self.assertTrue(storage.is_read_policy_applied(message_id))

    def test_existing_sync_state_migration_uses_last_uid_as_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            db_path = data_dir / "legacy-sync.db"
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL,
                    mailbox TEXT NOT NULL DEFAULT 'INBOX', uidvalidity TEXT NOT NULL, uid INTEGER NOT NULL,
                    received_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pendente',
                    category TEXT NOT NULL DEFAULT 'Outros', priority TEXT NOT NULL DEFAULT 'Normal',
                    created_at TEXT NOT NULL,
                    UNIQUE(account, mailbox, uidvalidity, uid)
                );
                CREATE TABLE sync_state (
                    account TEXT NOT NULL, mailbox TEXT NOT NULL, uidvalidity TEXT NOT NULL,
                    last_uid INTEGER NOT NULL DEFAULT 0, failed_uids TEXT NOT NULL DEFAULT '[]',
                    last_sync TEXT, PRIMARY KEY(account, mailbox)
                );
                INSERT INTO sync_state(account,mailbox,uidvalidity,last_uid,failed_uids,last_sync)
                VALUES('conta@yahoo.com.br','INBOX','55',987,'[]','2026-11-14');
            """)
            conn.commit(); conn.close()
            with patch("core.storage.DATA_DIR", data_dir), patch("core.storage.DB_PATH", db_path):
                from core import storage
                storage.init_db()
                state = storage.get_sync_state("conta@yahoo.com.br", "INBOX")
                self.assertEqual(state["last_uid"], 987)
                self.assertEqual(state["baseline_uid"], 987)


    def test_refresh_yahoo_read_status_mirrors_remote_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("core.storage.DATA_DIR", Path(tmp)), patch("core.storage.DB_PATH", Path(tmp) / "test.db"):
                from core import storage
                storage.init_db()
                base = {
                    "account": "conta@yahoo.com.br", "mailbox": "INBOX", "uidvalidity": "44",
                    "message_id": "", "sender_name": "Fornecedor", "sender_email": "f@example.com",
                    "received_at": "2026-01-01T10:00:00-03:00", "snippet": "Texto",
                    "category": "Outros", "priority": "Normal", "reason": "", "suggested_action": "",
                    "has_attachment": 0, "size_bytes": 100,
                }
                first_id = storage.save_message({**base, "uid": 10, "subject": "Mensagem lida"})
                second_id = storage.save_message({**base, "uid": 11, "subject": "Mensagem não lida"})
                updated = storage.refresh_yahoo_read_status("conta@yahoo.com.br", "INBOX", "44", [11])
                self.assertEqual(updated, 2)
                self.assertEqual(storage.get_message(first_id)["yahoo_read_status"], "Lido")
                self.assertEqual(storage.get_message(second_id)["yahoo_read_status"], "Não lido")
                self.assertEqual(storage.get_metrics()["yahoo_unread"], 1)

    def test_v01_database_migrates_without_losing_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            db_path = data_dir / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.executescript("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL,
                    mailbox TEXT NOT NULL DEFAULT 'INBOX', uidvalidity TEXT NOT NULL,
                    uid INTEGER NOT NULL, message_id TEXT, subject TEXT NOT NULL DEFAULT '(sem assunto)',
                    sender_name TEXT NOT NULL DEFAULT '', sender_email TEXT NOT NULL DEFAULT '',
                    received_at TEXT NOT NULL, snippet TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'Outros', priority TEXT NOT NULL DEFAULT 'Normal',
                    reason TEXT NOT NULL DEFAULT '', suggested_action TEXT NOT NULL DEFAULT '',
                    has_attachment INTEGER NOT NULL DEFAULT 0, size_bytes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'Pendente', created_at TEXT NOT NULL,
                    UNIQUE(account, mailbox, uidvalidity, uid)
                );
                CREATE INDEX idx_messages_date ON messages(received_at DESC);
                CREATE INDEX idx_messages_priority ON messages(priority);
                CREATE INDEX idx_messages_category ON messages(category);
                CREATE TABLE sync_state (
                    account TEXT NOT NULL, mailbox TEXT NOT NULL, uidvalidity TEXT NOT NULL,
                    last_uid INTEGER NOT NULL DEFAULT 0, failed_uids TEXT NOT NULL DEFAULT '[]',
                    last_sync TEXT, PRIMARY KEY(account, mailbox)
                );
                INSERT INTO messages(account,mailbox,uidvalidity,uid,subject,received_at,status,created_at)
                VALUES('legacy@yahoo.com','INBOX','10',5,'Mensagem antiga','2026-11-01T09:00:00-03:00','Resolvido','2026-11-01');
                INSERT INTO messages(account,mailbox,uidvalidity,uid,subject,received_at,status,created_at)
                VALUES('legacy@yahoo.com','INBOX','10',6,'Mensagem padrão','2026-11-02T09:00:00-03:00','Pendente','2026-11-02');
            """)
            conn.commit()
            conn.close()
            with patch("core.storage.DATA_DIR", data_dir), patch("core.storage.DB_PATH", db_path):
                from core import storage
                storage.init_db()
                item = storage.get_message(1)
                self.assertEqual(item["subject"], "Mensagem antiga")
                self.assertEqual(item["status"], "Resolvido")
                legacy_default = storage.get_message(2)
                self.assertEqual(legacy_default["status"], "Sem pendência")
                self.assertEqual(storage.get_metrics()["pending"], 0)
                self.assertIn("attachments_processed", item)
                self.assertIn("ai_summary", item)
                self.assertEqual(item["yahoo_read_status"], "Não sincronizado")
                self.assertIn("yahoo_status_error", item)
                self.assertTrue(item["read_policy_applied"])



if __name__ == "__main__":
    unittest.main()

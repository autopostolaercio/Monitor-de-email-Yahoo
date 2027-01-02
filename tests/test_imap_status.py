import unittest
from email.message import EmailMessage
from unittest.mock import patch

from core.yahoo_imap import YahooImapClient, _plain_text_from_message


class FakeImap:
    def __init__(self):
        self.select_calls = []
        self.uid_calls = []
        self.logged_out = False

    def login(self, username, password):
        return "OK", [b"Logged in"]

    def select(self, mailbox, readonly=False):
        self.select_calls.append((mailbox, readonly))
        return "OK", [b"1"]

    def response(self, name):
        return "UIDVALIDITY", [b"777"]

    def uid(self, command, *args):
        self.uid_calls.append((command, args))
        if command == "SEARCH" and args[1] == "UID" and ":" not in args[2]:
            requested = set(args[2].split(","))
            return "OK", [" ".join(uid for uid in ("1", "2", "3") if uid in requested).encode()]
        if command == "SEARCH":
            return "OK", [b"1 2 3"]
        if command == "STORE":
            return "OK", [b"Stored"]
        if command == "FETCH" and "BODY.PEEK[HEADER]" in str(args):
            header = (
                b"From: Financeiro <financeiro@example.com>\r\n"
                b"Subject: Boleto vence hoje\r\n"
                b"Date: Wed, 11 Nov 2026 10:00:00 -0300\r\n"
                b"Message-ID: <test@example.com>\r\n"
                b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            )
            return "OK", [(b'1 (UID 1 INTERNALDATE "11-Nov-2026 10:00:00 -0300" RFC822.SIZE 150 BODY[HEADER] {150}', header)]
        if command == "FETCH" and "BODY.PEEK[TEXT]" in str(args):
            return "OK", [(b"1 (UID 1 BODY[TEXT]<0> {29}", b"Por favor, pagar o boleto hoje.")]
        if command == "FETCH" and "RFC822.SIZE" in str(args):
            return "OK", [(b"1 (UID 1 RFC822.SIZE 150)", b"")]
        if command == "FETCH" and "BODY.PEEK[]" in str(args):
            return "OK", [(b"1 (UID 1 BODY[] {10}", b"raw-email")]
        return "NO", []

    def logout(self):
        self.logged_out = True
        return "BYE", [b"logout"]


class ImapReadWriteTests(unittest.TestCase):
    def test_connect_defaults_to_readonly(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            result = client.connect()
            self.assertEqual(fake.select_calls, [("INBOX", True)])
            self.assertEqual(result["uidvalidity"], "777")
            client.close()

    def test_connect_can_open_write_mode_for_status_updates(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=False)
            self.assertEqual(fake.select_calls, [("INBOX", False)])
            client.close()

    def test_search_unseen_uids_does_not_write_to_mailbox(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=True)
            uids = client.search_unseen_uids()
            client.close()
        self.assertEqual(uids, [1, 2, 3])
        self.assertFalse(any(call[0] == "STORE" for call in fake.uid_calls))

    def test_search_uids_after_filters_inclusive_boundary(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect()
            uids = client.search_uids_after(1)
            client.close()
        self.assertEqual(uids, [2, 3])

    def test_full_message_fetch_uses_body_peek(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect()
            raw = client.fetch_full_message(1)
            client.close()
        self.assertEqual(raw, b"raw-email")
        command_text = " ".join(str(call) for call in fake.uid_calls).upper()
        self.assertIn("BODY.PEEK[]", command_text)
        self.assertNotIn("STORE", command_text)

    def test_fetch_uses_peek_without_changing_read_flag(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=False)
            message = client.fetch_message(1)
            client.close()
        command_text = " ".join(str(call) for call in fake.uid_calls).upper()
        self.assertIn("BODY.PEEK[HEADER]", command_text)
        self.assertIn("BODY.PEEK[TEXT]", command_text)
        self.assertNotIn("STORE", command_text)
        self.assertEqual(message["priority"], "Alta")

    def test_html_preview_ignores_css_and_keeps_visible_body(self):
        message = EmailMessage()
        message["From"] = "Portal <portal@example.com>"
        message["Subject"] = "Documentos vencidos"
        message.add_alternative(
            """<html><head><style>body { font-family: Arial; } .main { color: red; }</style></head>
            <body><p>Prezado cliente,</p><p>Comunicamos que o Cartão CNPJ está vencido.</p>
            <p>Atualize o documento no portal.</p><script>alert('ignored');</script></body></html>""",
            subtype="html",
        )
        text = _plain_text_from_message(message)
        self.assertIn("Cartão CNPJ está vencido", text)
        self.assertNotIn("font-family", text)
        self.assertNotIn("alert", text)

    def test_plain_text_is_preferred_over_html_alternative(self):
        message = EmailMessage()
        message.set_content("O boleto vence amanhã.")
        message.add_alternative("<style>body{color:red}</style><p>Versão HTML</p>", subtype="html")
        text = _plain_text_from_message(message)
        self.assertIn("O boleto vence amanhã", text)
        self.assertNotIn("Versão HTML", text)

    def test_mark_as_read_sets_only_seen_flag(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=False)
            client.set_seen(42, is_read=True)
            client.close()
        self.assertIn(("STORE", ("42", "+FLAGS.SILENT", r"(\Seen)")), fake.uid_calls)

    def test_mark_as_unread_removes_only_seen_flag(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=False)
            client.set_seen(43, is_read=False)
            client.close()
        self.assertIn(("STORE", ("43", "-FLAGS.SILENT", r"(\Seen)")), fake.uid_calls)

    def test_readonly_connection_rejects_status_change(self):
        fake = FakeImap()
        with patch("core.yahoo_imap.imaplib.IMAP4_SSL", return_value=fake):
            client = YahooImapClient("conta@yahoo.com.br", "senha-de-teste")
            client.connect(readonly=True)
            with self.assertRaisesRegex(RuntimeError, "somente leitura"):
                client.set_seen(44, is_read=True)
            client.close()
        self.assertFalse(any(call[0] == "STORE" for call in fake.uid_calls))


if __name__ == "__main__":
    unittest.main()

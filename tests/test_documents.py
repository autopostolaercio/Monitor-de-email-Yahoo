import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from io import BytesIO

from core.document_processor import extract_xml, extract_pdf, process_raw_message, safe_attachment_path


class DocumentTests(unittest.TestCase):
    def test_extract_nfe_xml_details(self):
        xml = b'''<?xml version="1.0" encoding="UTF-8"?>
        <nfeProc xmlns="http://www.portalfiscal.inf.br/nfe">
          <NFe><infNFe Id="NFe12345678901234567890123456789012345678901234">
            <ide><nNF>987</nNF><dhEmi>2026-11-14T09:00:00-03:00</dhEmi></ide>
            <emit><CNPJ>12345678000199</CNPJ><xNome>Fornecedor Teste</xNome></emit>
            <total><ICMSTot><vNF>1250.75</vNF></ICMSTot></total>
          </infNFe></NFe>
        </nfeProc>'''
        text, details, status = extract_xml(xml)
        self.assertIn("nNF: 987", text)
        self.assertEqual(details["Número da nota"], "987")
        self.assertEqual(details["Valor total"], "1250.75")
        self.assertEqual(details["CNPJ"], "12345678000199")
        self.assertIn("extraído", status)

    def test_extract_pdf_without_text_is_reported(self):
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        data = BytesIO()
        writer.write(data)
        text, details, status = extract_pdf(data.getvalue())
        self.assertEqual(text, "")
        self.assertEqual(details["Páginas"], 1)
        self.assertIn("sem texto", status)

    def test_safe_attachment_path_rejects_parent_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("core.document_processor.DATA_DIR", Path(tmp)):
                with self.assertRaises(ValueError):
                    safe_attachment_path("../../Windows/System32/file.dll")

    def test_xml_parser_rejects_external_entities(self):
        malicious = b"""<?xml version='1.0'?><!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><foo>&xxe;</foo>"""
        with self.assertRaises(Exception):
            extract_xml(malicious)

    def test_process_message_saves_xml_attachment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("core.document_processor.DATA_DIR", root), \
                 patch("core.storage.DATA_DIR", root), \
                 patch("core.storage.DB_PATH", root / "monitor.db"):
                from core import storage
                storage.init_db()
                storage.save_message({
                    "account": "teste@yahoo.com.br", "mailbox": "INBOX", "uidvalidity": "1", "uid": 1,
                    "message_id": "<x@y>", "subject": "XML", "sender_name": "Fornecedor",
                    "sender_email": "f@example.com", "received_at": "2026-11-14T10:00:00-03:00",
                    "snippet": "segue xml", "category": "Notas fiscais e XML", "priority": "Normal",
                    "reason": "teste", "suggested_action": "consultar", "has_attachment": 1, "size_bytes": 500,
                })
                row = storage.list_messages(limit=1)[0]
                message = EmailMessage()
                message["From"] = "Fornecedor <f@example.com>"
                message["To"] = "teste@yahoo.com.br"
                message["Subject"] = "Envio de XML"
                message.set_content("Segue arquivo.")
                xml = b"<NFe><infNFe Id='NFe123'><ide><nNF>123</nNF></ide><total><vNF>99.90</vNF></total></infNFe></NFe>"
                message.add_attachment(xml, maintype="application", subtype="xml", filename="nota.xml")
                records = process_raw_message(message.as_bytes(), row["id"])
                self.assertEqual(len(records), 1)
                self.assertTrue((root / records[0]["stored_path"]).is_file())
                saved = storage.get_attachments_for_message(row["id"])
                self.assertEqual(saved[0]["original_name"], "nota.xml")
                self.assertEqual(saved[0]["extracted_data"]["Número da nota"], "123")


if __name__ == "__main__":
    unittest.main()

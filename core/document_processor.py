"""Processamento local e limitado de anexos XML e PDF."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import uuid
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as SafeET
from pypdf import PdfReader

from .config import DATA_DIR
from .storage import (
    get_attachment_queue,
    attachment_hash_exists,
    mark_attachments_processed,
    save_attachment,
)
from .yahoo_imap import MAILBOX, YahooImapClient, connection_lost

MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
MAX_MESSAGE_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 60
MAX_EXTRACTED_CHARS = 80_000
ALLOWED_EXTENSIONS = {".xml", ".pdf"}


def _safe_display_name(name: str) -> str:
    # Nunca usamos o nome enviado pelo remetente como caminho no disco.
    name = Path(name.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", name).strip(" .")
    return (name or "anexo_sem_nome")[:180]


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _first_text(root: Any, tag_name: str) -> str:
    for element in root.iter():
        if _local_tag(str(element.tag)).lower() == tag_name.lower() and element.text:
            value = element.text.strip()
            if value:
                return value
    return ""


def _xml_details(root: Any) -> dict[str, str]:
    details: dict[str, str] = {}
    wanted = {
        "nNF": "Número da nota", "dhEmi": "Data de emissão", "dEmi": "Data de emissão",
        "xNome": "Nome", "vNF": "Valor total", "CNPJ": "CNPJ",
        "CPF": "CPF", "chNFe": "Chave de acesso", "xFant": "Nome fantasia",
    }
    # Dá preferência ao ID da infNFe, quando existir.
    for element in root.iter():
        if _local_tag(str(element.tag)).lower() == "infnfe":
            identifier = element.attrib.get("Id", "")
            if identifier.upper().startswith("NFE"):
                details["Chave de acesso"] = identifier[3:]
                break
    for tag, label in wanted.items():
        value = _first_text(root, tag)
        if value and label not in details:
            details[label] = value
    details["Tipo de documento"] = "XML fiscal (possível NF-e)" if any(
        key in details for key in ("Número da nota", "Chave de acesso", "Valor total")
    ) else "Documento XML"
    return details


def extract_xml(data: bytes) -> tuple[str, dict[str, str], str]:
    root = SafeET.fromstring(data)
    details = _xml_details(root)
    lines: list[str] = []
    for element in root.iter():
        text = (element.text or "").strip()
        if text and len(lines) < 1500:
            tag = _local_tag(str(element.tag))
            lines.append(f"{tag}: {text}")
    extracted = "\n".join(lines)[:MAX_EXTRACTED_CHARS]
    status = "Texto XML extraído" if extracted else "XML válido sem texto reconhecível"
    return extracted, details, status


def extract_pdf(data: bytes) -> tuple[str, dict[str, Any], str]:
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted:
        raise ValueError("PDF protegido por senha; não foi possível extrair o texto.")
    page_count = len(reader.pages)
    pages_to_read = min(page_count, MAX_PDF_PAGES)
    chunks: list[str] = []
    total = 0
    for index in range(pages_to_read):
        text = reader.pages[index].extract_text() or ""
        if text:
            remaining = MAX_EXTRACTED_CHARS - total
            chunks.append(text[:remaining])
            total += min(len(text), remaining)
        if total >= MAX_EXTRACTED_CHARS:
            break
    extracted = "\n\n".join(chunks).strip()
    details: dict[str, Any] = {
        "Tipo de documento": "PDF",
        "Páginas": page_count,
        "Páginas analisadas": pages_to_read,
    }
    if page_count > MAX_PDF_PAGES:
        details["Observação"] = f"Limite de leitura aplicado: primeiras {MAX_PDF_PAGES} páginas."
    if extracted:
        status = "Texto PDF extraído"
    else:
        status = "PDF sem texto extraível (pode ser digitalização/imagem)"
        details["Observação"] = "Não foi aplicado OCR. O arquivo original foi preservado para consulta."
    return extracted, details, status


def _iter_supported_attachments(raw_message: bytes):
    message = BytesParser(policy=policy.default).parsebytes(raw_message)
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if not filename:
            continue
        safe_name = _safe_display_name(str(filename))
        extension = Path(safe_name).suffix.lower()
        content_type = part.get_content_type() or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        if extension not in ALLOWED_EXTENSIONS:
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes) or not payload:
            continue
        yield safe_name, extension, content_type, payload


def process_raw_message(raw_message: bytes, message_db_id: int) -> list[dict[str, Any]]:
    """Extrai e salva anexos suportados; nenhum arquivo é executado."""
    records: list[dict[str, Any]] = []
    attachment_dir = DATA_DIR / "attachments"
    attachment_dir.mkdir(parents=True, exist_ok=True)
    total_size = 0

    for original_name, extension, mime_type, payload in _iter_supported_attachments(raw_message):
        if len(payload) > MAX_ATTACHMENT_BYTES:
            raise ValueError(
                f"O anexo '{original_name}' excede o limite de {MAX_ATTACHMENT_BYTES / (1024 * 1024):.0f} MB; não foi baixado."
            )
        total_size += len(payload)
        if total_size > MAX_MESSAGE_BYTES:
            raise ValueError("Os anexos excederam o limite total de processamento por mensagem.")

        digest = hashlib.sha256(payload).hexdigest()
        if attachment_hash_exists(message_db_id, digest):
            continue
        stored_name = f"{uuid.uuid4().hex}{extension}"
        destination = attachment_dir / stored_name
        destination.write_bytes(payload)

        extracted_text = ""
        extracted_data: dict[str, Any] = {}
        try:
            if extension == ".xml":
                extracted_text, extracted_data, extraction_status = extract_xml(payload)
            else:
                extracted_text, extracted_data, extraction_status = extract_pdf(payload)
        except Exception as exc:
            extraction_status = f"Falha na extração: {str(exc)[:250]}"
            extracted_data = {"Tipo de documento": "XML" if extension == ".xml" else "PDF"}

        item = {
            "message_db_id": message_db_id,
            "original_name": original_name,
            "stored_name": stored_name,
            "mime_type": mime_type,
            "extension": extension.lstrip("."),
            "size_bytes": len(payload),
            "sha256": digest,
            "stored_path": str(Path("attachments") / stored_name),
            "extracted_text": extracted_text,
            "extracted_data": extracted_data,
            "extraction_status": extraction_status,
        }
        save_attachment(item)
        records.append(item)
    return records


def process_pending_attachments(
    username: str, app_password: str, limit: int = 20
) -> tuple[int, int, list[str]]:
    """Processa fila antiga/recente via IMAP somente leitura e devolve (mensagens, arquivos, erros)."""
    queue = get_attachment_queue(username, MAILBOX, limit)
    if not queue:
        return 0, 0, []

    client = YahooImapClient(username, app_password)
    processed_messages = 0
    files_saved = 0
    errors: list[str] = []
    try:
        client.connect()
        for message in queue:
            try:
                if message["account"] != client.username or message["mailbox"] != MAILBOX:
                    raise RuntimeError("Conta ou pasta divergente na fila de anexos.")
                if str(message["uidvalidity"]) != str(client.uidvalidity):
                    raise RuntimeError("A pasta Yahoo mudou desde a importação; sincronize novamente antes de processar este anexo.")
                raw = client.fetch_full_message(int(message["uid"]), max_bytes=MAX_MESSAGE_BYTES)
                records = process_raw_message(raw, int(message["id"]))
                mark_attachments_processed(int(message["id"]))
                processed_messages += 1
                files_saved += len(records)
            except Exception as exc:
                if connection_lost(exc):
                    # Uma queda de sessão mantém este item e os seguintes na fila.
                    raise
                mark_attachments_processed(int(message["id"]), str(exc))
                errors.append(f"{message['subject'][:70]}: {str(exc)[:180]}")
    finally:
        client.close()
    return processed_messages, files_saved, errors[:10]


def safe_attachment_path(stored_path: str) -> Path:
    """Resolve caminhos do banco e impede sair da pasta de dados."""
    base = DATA_DIR.resolve()
    candidate = (base / stored_path).resolve()
    if candidate != base and base not in candidate.parents:
        raise ValueError("Caminho de anexo inválido.")
    return candidate

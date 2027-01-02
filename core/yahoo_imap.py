"""Cliente IMAP Yahoo com leitura protegida e atualização controlada da flag Seen."""
from __future__ import annotations

import email
import imaplib
import re
import ssl
from datetime import datetime, timezone
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

from .classifier import classify_message
from .message_summary import extract_visible_html, normalize_email_text

IMAP_HOST = "imap.mail.yahoo.com"
IMAP_PORT = 993
MAILBOX = "INBOX"
BODY_PREVIEW_BYTES = 12_000


def _decode_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value))).strip()
    except (LookupError, UnicodeError, TypeError):
        return value.strip()


def _extract_literal(data: list[Any]) -> bytes:
    chunks: list[bytes] = []
    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
            chunks.append(item[1])
    return b"\r\n".join(chunks)


def _meta_from_fetch(data: list[Any]) -> tuple[str | None, int]:
    internal_date = None
    size = 0
    for item in data or []:
        if isinstance(item, tuple) and item and isinstance(item[0], bytes):
            line = item[0].decode("ascii", errors="ignore")
            date_match = re.search(r'INTERNALDATE "([^"]+)"', line)
            size_match = re.search(r"RFC822\.SIZE (\d+)", line)
            if date_match:
                internal_date = date_match.group(1)
            if size_match:
                size = int(size_match.group(1))
    return internal_date, size


def _parse_internal_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%d-%b-%Y %H:%M:%S %z")
    except ValueError:
        return None


def _plain_text_from_message(msg: email.message.Message) -> str:
    """Prefere text/plain; na ausência, extrai somente texto visível do HTML."""
    plain_candidates: list[str] = []
    html_candidates: list[str] = []
    parts = msg.walk() if msg.is_multipart() else [msg]

    for part in parts:
        content_type = part.get_content_type().lower()
        disposition = (part.get_content_disposition() or "").lower()
        if disposition == "attachment" or part.get_filename():
            continue
        if content_type not in {"text/plain", "text/html"}:
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError, AttributeError, TypeError):
            payload = part.get_payload(decode=True)
            charset = part.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace") if isinstance(payload, bytes) else str(payload or "")

        if content_type == "text/plain":
            cleaned = normalize_email_text(str(content))
            if cleaned:
                plain_candidates.append(cleaned)
        else:
            cleaned = extract_visible_html(str(content))
            if cleaned:
                html_candidates.append(cleaned)

    # Evita duplicar a alternativa HTML quando o e-mail já contém text/plain.
    candidates = plain_candidates or html_candidates
    if not candidates:
        return ""
    return max(candidates, key=len)


def _received_at(msg: email.message.Message, internal_date: str | None) -> str:
    parsed = _parse_internal_date(internal_date)
    if parsed is None:
        try:
            parsed = parsedate_to_datetime(msg.get("Date", ""))
        except (TypeError, ValueError, OverflowError):
            parsed = None
    if parsed is None:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().isoformat(timespec="seconds")


def connection_lost(exc: Exception | str) -> bool:
    """O IMAP pode sinalizar BYE como abort ou como erro de comando."""
    if isinstance(exc, (imaplib.IMAP4.abort, ConnectionError, TimeoutError, ssl.SSLEOFError)):
        return True
    detail = str(exc).casefold()
    return "server logging out" in detail or "illegal in state logout" in detail


class YahooImapClient:
    def __init__(self, username: str, app_password: str, timeout: int = 25) -> None:
        self.username = username.strip()
        self.app_password = app_password
        self.timeout = timeout
        self.connection: imaplib.IMAP4_SSL | None = None
        self.uidvalidity = ""
        self.readonly = True

    def connect(self, readonly: bool = True) -> dict[str, Any]:
        context = ssl.create_default_context()
        self.connection = imaplib.IMAP4_SSL(
            IMAP_HOST, IMAP_PORT, ssl_context=context, timeout=self.timeout
        )
        self.connection.login(self.username, self.app_password)
        # readonly=True usa EXAMINE; readonly=False usa SELECT para permitir STORE.
        self.readonly = bool(readonly)
        status, data = self.connection.select(MAILBOX, readonly=self.readonly)
        if status != "OK":
            self.close()
            mode = "somente leitura" if self.readonly else "leitura e atualização de status"
            raise RuntimeError(f"Não foi possível abrir a pasta {MAILBOX} em modo {mode}.")
        try:
            response = self.connection.response("UIDVALIDITY")
            raw = response[1][0] if response and len(response) > 1 and response[1] else b"0"
            self.uidvalidity = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
        except Exception:
            self.uidvalidity = "0"
        if not self.uidvalidity.isdigit() or int(self.uidvalidity) <= 0:
            self.close()
            raise RuntimeError("O Yahoo não confirmou a versão da pasta (UIDVALIDITY).")
        count = int(data[0]) if data and data[0] else 0
        return {"mailbox": MAILBOX, "messages_on_server": count, "uidvalidity": self.uidvalidity}

    def search_all_uids(self) -> list[int]:
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        status, data = self.connection.uid("SEARCH", None, "ALL")
        if status != "OK":
            raise RuntimeError("O Yahoo não retornou a lista de mensagens.")
        raw = data[0] if data and data[0] else b""
        return [int(value) for value in raw.split() if value.isdigit()]

    def search_existing_uids(self, uids: list[int]) -> set[int]:
        """Consulta somente os identificadores da fila, sem baixar o conteúdo."""
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        existing = set()
        for start in range(0, len(uids), 100):
            batch = set(uids[start:start + 100])
            sequence = ",".join(str(uid) for uid in sorted(batch))
            status, data = self.connection.uid("SEARCH", None, "UID", sequence)
            if status != "OK" or not data or not isinstance(data[0], bytes):
                raise RuntimeError("O Yahoo não confirmou quais mensagens continuam na INBOX.")
            values = data[0].split()
            if not all(value.isdigit() for value in values):
                raise RuntimeError("Resposta inválida ao conferir a fila no Yahoo.")
            found = {int(value) for value in values}
            if not found.issubset(batch):
                raise RuntimeError("O Yahoo retornou identificadores fora da consulta. A fila foi preservada.")
            existing.update(found)
        return existing

    def search_unseen_uids(self) -> list[int]:
        """Retorna UIDs atualmente não lidos no servidor, sem alterar qualquer flag."""
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        status, data = self.connection.uid("SEARCH", None, "UNSEEN")
        if status != "OK":
            raise RuntimeError("O Yahoo não retornou a lista de mensagens não lidas.")
        raw = data[0] if data and data[0] else b""
        return [int(value) for value in raw.split() if value.isdigit()]

    def search_uids_after(self, last_uid: int) -> list[int]:
        """Busca UIDs posteriores ao último checkpoint; filtra o limite inclusivo de UID:* ."""
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        first_uid = max(1, int(last_uid) + 1)
        status, data = self.connection.uid("SEARCH", None, "UID", f"{first_uid}:*")
        if status != "OK":
            raise RuntimeError("O Yahoo não retornou a lista de mensagens novas.")
        raw = data[0] if data and data[0] else b""
        return [int(value) for value in raw.split() if value.isdigit() and int(value) > last_uid]

    def set_seen(self, uid: int, is_read: bool) -> None:
        r"""Atualiza exclusivamente a flag IMAP \Seen da mensagem indicada por UID."""
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        if self.readonly:
            raise RuntimeError("A conexão IMAP está em somente leitura; não é possível alterar o status.")
        operation = "+FLAGS.SILENT" if is_read else "-FLAGS.SILENT"
        status, data = self.connection.uid("STORE", str(int(uid)), operation, r"(\Seen)")
        if status != "OK":
            detail = " ".join(
                item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item)
                for item in (data or [])
            )[:240]
            target = "lida" if is_read else "não lida"
            raise RuntimeError(f"O Yahoo não confirmou a alteração para {target} (UID {uid}). {detail}".strip())

    def fetch_message(self, uid: int) -> dict[str, Any]:
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")

        # BODY.PEEK não altera a flag \Seen, mesmo quando a pasta está em modo de gravação.
        status, header_data = self.connection.uid(
            "FETCH", str(uid), "(BODY.PEEK[HEADER] INTERNALDATE RFC822.SIZE)"
        )
        if status != "OK":
            raise RuntimeError(f"Falha ao ler os cabeçalhos da mensagem UID {uid}.")
        header_bytes = _extract_literal(header_data)
        if not header_bytes:
            raise RuntimeError(f"Cabeçalhos ausentes para o UID {uid}.")
        internal_date, size_bytes = _meta_from_fetch(header_data)

        status, body_data = self.connection.uid(
            "FETCH", str(uid), f"(BODY.PEEK[TEXT]<0.{BODY_PREVIEW_BYTES}>)"
        )
        if status != "OK" or not any(
            isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes)
            for item in body_data or []
        ):
            raise RuntimeError(f"Falha ao consultar o corpo da mensagem UID {uid}.")
        body_bytes = _extract_literal(body_data)
        expected = min(BODY_PREVIEW_BYTES, max(0, size_bytes - len(header_bytes)))
        if len(body_bytes) < expected:
            raise RuntimeError(f"Corpo incompleto na resposta para o UID {uid}.")

        raw_message = header_bytes.rstrip(b"\r\n") + b"\r\n\r\n" + body_bytes
        msg = BytesParser(policy=policy.default).parsebytes(raw_message)

        subject = _decode_header(msg.get("Subject")) or "(sem assunto)"
        display_name, sender_email = parseaddr(_decode_header(msg.get("From")))
        display_name = display_name.strip() or sender_email
        snippet = _plain_text_from_message(msg)[:4000]
        content_type = str(msg.get("Content-Type", "")).lower()
        has_attachment = bool(
            "multipart/mixed" in content_type
            or "application/" in content_type
            or any(part.get_filename() or part.get_content_disposition() == "attachment" for part in msg.walk())
        )
        classification = classify_message(subject, sender_email, snippet)

        review_reason = ""
        if not snippet.strip():
            review_reason = "Sem texto visível para classificar."
        elif len(body_bytes) >= BODY_PREVIEW_BYTES or len(snippet) >= 4000:
            review_reason = "Prévia no limite de leitura. Confira o restante no Yahoo."

        return {
            "review_reason": review_reason,
            "account": self.username,
            "mailbox": MAILBOX,
            "uidvalidity": self.uidvalidity or "0",
            "uid": int(uid),
            "message_id": str(msg.get("Message-ID", "")).strip(),
            "subject": subject[:500],
            "sender_name": display_name[:250],
            "sender_email": sender_email[:320],
            "received_at": _received_at(msg, internal_date),
            "snippet": snippet,
            "category": classification.category,
            "priority": classification.priority,
            "reason": classification.reason,
            "suggested_action": classification.suggested_action,
            "has_attachment": int(has_attachment),
            "size_bytes": int(size_bytes),
        }

    def close(self) -> None:
        if self.connection is not None:
            try:
                self.connection.logout()
            except Exception:
                pass
            finally:
                self.connection = None

    def __enter__(self) -> "YahooImapClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def fetch_message_text(self, message: dict[str, Any]) -> str:
        """Lê o texto por UID na pasta selecionada e descarta o conteúdo bruto."""
        if (
            message["account"] != self.username
            or message["mailbox"] != MAILBOX
            or str(message["uidvalidity"]) != str(self.uidvalidity)
        ):
            raise RuntimeError("Conta ou pasta alterada. Atualize a caixa antes de abrir a mensagem.")
        raw = self.fetch_full_message(int(message["uid"]))
        parsed = BytesParser(policy=policy.default).parsebytes(raw)
        return _plain_text_from_message(parsed)

    def fetch_full_message(self, uid: int, max_bytes: int = 25 * 1024 * 1024) -> bytes:
        r"""Baixa a mensagem completa com BODY.PEEK[], sem alterar a flag \Seen."""
        if self.connection is None:
            raise RuntimeError("Conexão IMAP não iniciada.")
        status, meta = self.connection.uid("FETCH", str(uid), "(RFC822.SIZE)")
        if status != "OK":
            raise RuntimeError(f"Não foi possível consultar o tamanho da mensagem UID {uid}.")
        _, size = _meta_from_fetch(meta)
        if size and size > max_bytes:
            raise ValueError(
                f"Mensagem UID {uid} tem {size / (1024 * 1024):.1f} MB; "
                f"o limite de processamento é {max_bytes / (1024 * 1024):.0f} MB."
            )
        status, data = self.connection.uid("FETCH", str(uid), "(BODY.PEEK[])")
        if status != "OK":
            raise RuntimeError(f"Não foi possível baixar a mensagem UID {uid} com BODY.PEEK[].")
        raw = _extract_literal(data)
        if len(raw) > max_bytes:
            raise ValueError(
                f"A mensagem UID {uid} ultrapassou o limite de {max_bytes / (1024 * 1024):.0f} MB."
            )
        if not raw:
            raise RuntimeError(f"O Yahoo retornou a mensagem UID {uid} sem conteúdo.")
        return raw

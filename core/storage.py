"""Persistência local com SQLite e migrações compatíveis com a v0.1."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import DATA_DIR

DB_PATH = DATA_DIR / "monitor.db"


def connect_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db_connection():
    conn = connect_db()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, declaration: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if name not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def init_db() -> None:
    with db_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account TEXT NOT NULL,
                mailbox TEXT NOT NULL DEFAULT 'INBOX',
                uidvalidity TEXT NOT NULL,
                uid INTEGER NOT NULL,
                message_id TEXT,
                subject TEXT NOT NULL DEFAULT '(sem assunto)',
                sender_name TEXT NOT NULL DEFAULT '',
                sender_email TEXT NOT NULL DEFAULT '',
                received_at TEXT NOT NULL,
                snippet TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'Outros',
                priority TEXT NOT NULL DEFAULT 'Normal',
                reason TEXT NOT NULL DEFAULT '',
                suggested_action TEXT NOT NULL DEFAULT '',
                has_attachment INTEGER NOT NULL DEFAULT 0,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'Sem pendência',
                status_explicit INTEGER NOT NULL DEFAULT 0,
                attachments_processed INTEGER NOT NULL DEFAULT 0,
                attachment_error TEXT NOT NULL DEFAULT '',
                ai_summary TEXT NOT NULL DEFAULT '',
                ai_analyzed_at TEXT NOT NULL DEFAULT '',
                yahoo_read_status TEXT NOT NULL DEFAULT 'Não sincronizado',
                yahoo_status_updated_at TEXT NOT NULL DEFAULT '',
                yahoo_status_error TEXT NOT NULL DEFAULT '',
                read_policy_applied INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                UNIQUE(account, mailbox, uidvalidity, uid)
            );
            CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(received_at DESC);
            CREATE INDEX IF NOT EXISTS idx_messages_priority ON messages(priority);
            CREATE INDEX IF NOT EXISTS idx_messages_category ON messages(category);

            CREATE TABLE IF NOT EXISTS sync_state (
                account TEXT NOT NULL,
                mailbox TEXT NOT NULL,
                uidvalidity TEXT NOT NULL,
                last_uid INTEGER NOT NULL DEFAULT 0,
                failed_uids TEXT NOT NULL DEFAULT '[]',
                last_sync TEXT,
                baseline_uid INTEGER NOT NULL DEFAULT -1,
                PRIMARY KEY(account, mailbox)
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_db_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                extension TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                extracted_text TEXT NOT NULL DEFAULT '',
                extracted_data TEXT NOT NULL DEFAULT '{}',
                extraction_status TEXT NOT NULL DEFAULT 'Não processado',
                created_at TEXT NOT NULL,
                UNIQUE(message_db_id, sha256)
            );
            CREATE INDEX IF NOT EXISTS idx_attachments_type ON attachments(extension);
            """
        )
        # Migra o estado local de acompanhamento sem confundi-lo com a leitura no Yahoo.
        # Nas versões anteriores todas as mensagens nasciam como "Pendente", mesmo sem
        # uma ação criada pelo usuário. Converte esses estados automáticos uma única vez.
        message_columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
        had_status_explicit = "status_explicit" in message_columns
        _ensure_column(conn, "messages", "status_explicit", "INTEGER NOT NULL DEFAULT 0")
        if not had_status_explicit:
            conn.execute(
                "UPDATE messages SET status='Sem pendência', status_explicit=0 WHERE status='Pendente'"
            )

        # Compatibilidade com bancos criados pelas versões 0.1 a 0.3.
        _ensure_column(conn, "messages", "attachments_processed", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "messages", "attachment_error", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "messages", "ai_summary", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "messages", "ai_analyzed_at", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "messages", "yahoo_read_status", "TEXT NOT NULL DEFAULT 'Não sincronizado'")
        _ensure_column(conn, "messages", "yahoo_status_updated_at", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "messages", "yahoo_status_error", "TEXT NOT NULL DEFAULT ''")
        # Mensagens já existentes nunca devem receber novamente a política automática.
        _ensure_column(conn, "messages", "read_policy_applied", "INTEGER NOT NULL DEFAULT 1")
        # O UID de referência separa o lote histórico inicial das mensagens que chegaram depois.
        _ensure_column(conn, "messages", "review_important", "INTEGER")
        _ensure_column(conn, "messages", "review_reason", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "sync_state", "last_success", "TEXT")
        _ensure_column(conn, "sync_state", "last_error", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "sync_state", "baseline_uid", "INTEGER NOT NULL DEFAULT -1")
        conn.execute("UPDATE sync_state SET baseline_uid=last_uid WHERE baseline_uid<0")
        conn.execute("""CREATE INDEX IF NOT EXISTS idx_inbox_page
                        ON messages(account, mailbox, uidvalidity, received_at DESC, id DESC)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_yahoo_read_status ON messages(yahoo_read_status)")


def get_sync_state(account: str, mailbox: str = "INBOX") -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute(
            "SELECT * FROM sync_state WHERE account=? AND mailbox=?", (account, mailbox)
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    try:
        result["failed_uids"] = [int(x) for x in json.loads(result["failed_uids"])]
    except (ValueError, TypeError, json.JSONDecodeError):
        result["failed_uids"] = []
    return result


def save_sync_state(
    account: str, mailbox: str, uidvalidity: str, last_uid: int,
    failed_uids: list[int], last_sync: str | None = None, baseline_uid: int | None = None,
) -> None:
    baseline = int(last_uid if baseline_uid is None else baseline_uid)
    with db_connection() as conn:
        conn.execute(
            """INSERT INTO sync_state(account, mailbox, uidvalidity, last_uid, failed_uids, last_sync, baseline_uid)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(account, mailbox) DO UPDATE SET
                 uidvalidity=excluded.uidvalidity, last_uid=excluded.last_uid,
                 failed_uids=excluded.failed_uids, last_sync=excluded.last_sync,
                 last_success=CASE WHEN sync_state.uidvalidity=excluded.uidvalidity
                                   THEN sync_state.last_success END,
                 baseline_uid=excluded.baseline_uid""",
            (account, mailbox, uidvalidity, last_uid, json.dumps(sorted(set(failed_uids))), last_sync, baseline),
        )


def record_sync_result(account: str, mailbox: str, error: str = "") -> None:
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with db_connection() as conn:
        conn.execute(
            """INSERT INTO sync_state(account, mailbox, uidvalidity, last_sync, last_success, last_error)
               VALUES(?,?, '', ?, ?, ?)
               ON CONFLICT(account, mailbox) DO UPDATE SET
                 last_sync=excluded.last_sync, last_error=excluded.last_error,
                 last_success=COALESCE(excluded.last_success, sync_state.last_success)""",
            (account, mailbox, now, None if error else now, error[:300]),
        )


def save_message(message: dict[str, Any]) -> int:
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    fields = (
        "account", "mailbox", "uidvalidity", "uid", "message_id", "subject",
        "sender_name", "sender_email", "received_at", "snippet", "category",
        "priority", "reason", "suggested_action", "has_attachment", "size_bytes",
        "review_reason", "status", "status_explicit", "read_policy_applied",
    )
    values = [message.get(field) for field in fields[:-4]]
    values.extend([
        message.get("review_reason", ""), message.get("status", "Sem pendência"),
        int(message.get("status_explicit", 0)), int(message.get("read_policy_applied", 1)),
    ])
    with db_connection() as conn:
        conn.execute(
            f"""INSERT INTO messages({','.join(fields)}, created_at)
                VALUES({','.join('?' for _ in range(len(fields) + 1))})
                ON CONFLICT(account, mailbox, uidvalidity, uid) DO UPDATE SET
                message_id=excluded.message_id, subject=excluded.subject,
                sender_name=excluded.sender_name, sender_email=excluded.sender_email,
                received_at=excluded.received_at, snippet=excluded.snippet,
                category=excluded.category, priority=excluded.priority,
                reason=excluded.reason, suggested_action=excluded.suggested_action,
                review_reason=CASE WHEN messages.review_important IS NULL
                                   THEN excluded.review_reason ELSE '' END,
                has_attachment=excluded.has_attachment, size_bytes=excluded.size_bytes""",
            (*values, now),
        )
        row = conn.execute(
            "SELECT id FROM messages WHERE account=? AND mailbox=? AND uidvalidity=? AND uid=?",
            (message["account"], message["mailbox"], message["uidvalidity"], message["uid"]),
        ).fetchone()
        return int(row["id"])


def is_read_policy_applied(message_db_id: int) -> bool:
    with db_connection() as conn:
        row = conn.execute(
            "SELECT read_policy_applied FROM messages WHERE id=?", (int(message_db_id),)
        ).fetchone()
    return bool(row[0]) if row else True


def mark_read_policy_applied(message_db_id: int) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE messages SET read_policy_applied=1 WHERE id=?", (int(message_db_id),)
        )


def completed_imports(account: str, mailbox: str, uidvalidity: str, uids: list[int]) -> set[int]:
    """Identifica tentativas que já concluíram a gravação e a política de leitura."""
    done = set()
    with db_connection() as conn:
        for start in range(0, len(uids), 500):
            batch = uids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""SELECT uid FROM messages
                    WHERE account=? AND mailbox=? AND uidvalidity=? AND read_policy_applied=1
                    AND uid IN ({placeholders})""",
                (account, mailbox, uidvalidity, *batch),
            )
            done.update(row["uid"] for row in rows)
    return done


def get_messages_for_yahoo_status_sync(account: str, mailbox: str, uidvalidity: str) -> list[dict[str, Any]]:
    """Lista mensagens locais associadas à versão atual da pasta Yahoo."""
    with db_connection() as conn:
        rows = conn.execute(
            """SELECT id, uid, priority FROM messages
               WHERE account=? AND mailbox=? AND uidvalidity=?
               ORDER BY uid""",
            (account, mailbox, uidvalidity),
        ).fetchall()
    return [dict(row) for row in rows]


def refresh_yahoo_read_status(
    account: str, mailbox: str, uidvalidity: str, unread_uids: list[int]
) -> int:
    """Atualiza o espelho local do status lido/não lido observado no Yahoo."""
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    unread = sorted({int(uid) for uid in unread_uids if int(uid) > 0})
    with db_connection() as conn:
        conn.execute(
            """UPDATE messages
               SET yahoo_read_status='Lido', yahoo_status_updated_at=?, yahoo_status_error=''
               WHERE account=? AND mailbox=? AND uidvalidity=?""",
            (now, account, mailbox, str(uidvalidity)),
        )
        if unread:
            placeholders = ",".join("?" for _ in unread)
            conn.execute(
                f"""UPDATE messages
                    SET yahoo_read_status='Não lido', yahoo_status_updated_at=?, yahoo_status_error=''
                    WHERE account=? AND mailbox=? AND uidvalidity=? AND uid IN ({placeholders})""",
                (now, account, mailbox, str(uidvalidity), *unread),
            )
        row = conn.execute(
            """SELECT COUNT(*) FROM messages
               WHERE account=? AND mailbox=? AND uidvalidity=?""",
            (account, mailbox, str(uidvalidity)),
        ).fetchone()
        return int(row[0]) if row else 0


def update_yahoo_read_status(message_db_id: int, status: str, error: str = "") -> None:
    allowed = {"Lido", "Não lido", "Erro", "Não sincronizado"}
    if status not in allowed:
        raise ValueError("Status de leitura Yahoo inválido.")
    now = datetime.now().astimezone().isoformat(timespec="seconds") if status != "Não sincronizado" else ""
    with db_connection() as conn:
        conn.execute(
            """UPDATE messages SET yahoo_read_status=?, yahoo_status_updated_at=?, yahoo_status_error=?
               WHERE id=?""",
            (status, now, error[:1000], int(message_db_id)),
        )


def count_messages() -> int:
    with db_connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])


def _scope(account: str | None, mailbox: str, prefix: str = "") -> tuple[str, list[Any]]:
    """Sem conta, preserva as consultas globais usadas nas ferramentas locais."""
    if account is None:
        return "1", []
    return (
        f"{prefix}account=? AND {prefix}mailbox=? AND {prefix}uidvalidity=COALESCE("
        "(SELECT NULLIF(uidvalidity,'') FROM sync_state WHERE account=? AND mailbox=?), "
        f"{prefix}uidvalidity)",
        [account, mailbox, account, mailbox],
    )


def get_metrics(account: str | None = None, mailbox: str = "INBOX") -> dict[str, int]:
    scope, params = _scope(account, mailbox, "m.")
    with db_connection() as conn:
        row = conn.execute(
            f"""SELECT COUNT(*) AS total,
                COUNT(*) FILTER (WHERE priority='Alta' AND status!='Resolvido') AS high,
                COUNT(*) FILTER (WHERE priority='Atenção' AND status!='Resolvido') AS attention,
                COUNT(*) FILTER (WHERE status='Pendente' AND status_explicit=1) AS pending,
                COUNT(*) FILTER (WHERE yahoo_read_status='Não lido') AS yahoo_unread,
                COUNT(*) FILTER (WHERE has_attachment=1) AS attachments,
                COUNT(*) FILTER (WHERE has_attachment=1 AND attachments_processed=0) AS unprocessed_attachments,
                COUNT(*) FILTER (WHERE attachment_error!='') AS attachment_errors,
                COUNT(*) FILTER (WHERE priority='Normal' AND review_important IS NOT NULL) AS reviewed_normal,
                COUNT(*) FILTER (WHERE priority='Normal' AND review_important=1) AS missed_important,
                COUNT(*) FILTER (WHERE review_reason!='') AS review
                FROM messages m WHERE {scope}""", params
        ).fetchone()
        metrics = dict(row)
        metrics["documents"] = conn.execute(
            f"""SELECT COUNT(*) FROM attachments a JOIN messages m ON m.id=a.message_db_id
                WHERE {scope}""", params
        ).fetchone()[0]
    return metrics


def complete_review(message_db_id: int, important: bool) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE messages SET review_reason='', review_important=? WHERE id=?",
            (int(important), message_db_id),
        )


def list_messages(
    search: str = "", category: str = "Todas", priority: str = "Todas",
    status: str = "Todos", limit: int = 500, date_from: str | None = None,
    date_to: str | None = None, *, account: str | None = None, mailbox: str = "INBOX",
    unread_only: bool = False, review_only: bool = False, offset: int = 0,
    attachment_errors_only: bool = False,
) -> list[dict[str, Any]]:
    scope, params = _scope(account, mailbox)
    clauses = [scope]
    if unread_only:
        clauses.append("yahoo_read_status='Não lido'")
    if review_only:
        clauses.append("review_reason!=''")
    if attachment_errors_only:
        clauses.append("attachment_error!=''")
    if search.strip():
        term = f"%{search.strip()}%"
        clauses.append("(subject LIKE ? OR sender_name LIKE ? OR sender_email LIKE ? OR snippet LIKE ?)")
        params.extend([term, term, term, term])
    if category != "Todas":
        clauses.append("category=?"); params.append(category)
    if priority != "Todas":
        clauses.append("priority=?"); params.append(priority)
    if status != "Todos":
        clauses.append("status=?"); params.append(status)
    if date_from:
        clauses.append("substr(received_at,1,10)>=?"); params.append(date_from)
    if date_to:
        clauses.append("substr(received_at,1,10)<=?"); params.append(date_to)
    where = " WHERE " + " AND ".join(clauses)
    with db_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM messages{where} ORDER BY received_at DESC,id DESC LIMIT ? OFFSET ?",
            (*params, int(limit), int(offset)),
        ).fetchall()
    return [dict(row) for row in rows]


def get_message(message_db_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id=?", (message_db_id,)).fetchone()
    return dict(row) if row else None


def update_status(message_db_id: int, status: str) -> None:
    if status not in {"Sem pendência", "Pendente", "Resolvido"}:
        raise ValueError("Status inválido.")
    with db_connection() as conn:
        conn.execute(
            "UPDATE messages SET status=?, status_explicit=1 WHERE id=?",
            (status, message_db_id),
        )


def category_counts(account: str | None = None, mailbox: str = "INBOX") -> list[tuple[str, int]]:
    scope, params = _scope(account, mailbox)
    with db_connection() as conn:
        rows = conn.execute(
            f"SELECT category,COUNT(*) AS total FROM messages WHERE {scope} GROUP BY category ORDER BY total DESC", params
        ).fetchall()
    return [(row["category"], int(row["total"])) for row in rows]


def get_attachment_queue(account: str, mailbox: str, limit: int = 20) -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute(
            """SELECT m.* FROM messages m JOIN sync_state s
               ON m.account=s.account AND m.mailbox=s.mailbox AND m.uidvalidity=s.uidvalidity
               WHERE m.account=? AND m.mailbox=? AND has_attachment=1 AND attachments_processed=0
               ORDER BY m.id LIMIT ?""", (account, mailbox, int(limit))
        ).fetchall()
    return [dict(row) for row in rows]


def mark_attachments_processed(message_db_id: int, error: str = "") -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE messages SET attachments_processed=1, attachment_error=? WHERE id=?",
            (error[:1000], message_db_id),
        )


def reset_failed_attachment_processing(account: str, mailbox: str) -> int:
    scope, params = _scope(account, mailbox)
    with db_connection() as conn:
        cur = conn.execute(
            f"UPDATE messages SET attachments_processed=0, attachment_error='' WHERE attachment_error!='' AND {scope}", params
        )
        return int(cur.rowcount)


def attachment_hash_exists(message_db_id: int, sha256: str) -> bool:
    with db_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM attachments WHERE message_db_id=? AND sha256=? LIMIT 1",
            (message_db_id, sha256),
        ).fetchone()
    return row is not None


def save_attachment(item: dict[str, Any]) -> int:
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with db_connection() as conn:
        conn.execute(
            """INSERT INTO attachments(
                message_db_id,original_name,stored_name,mime_type,extension,size_bytes,
                sha256,stored_path,extracted_text,extracted_data,extraction_status,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(message_db_id,sha256) DO UPDATE SET
                extracted_text=excluded.extracted_text, extracted_data=excluded.extracted_data,
                extraction_status=excluded.extraction_status""",
            (
                item["message_db_id"], item["original_name"], item["stored_name"],
                item["mime_type"], item["extension"], item["size_bytes"], item["sha256"],
                item["stored_path"], item.get("extracted_text", ""),
                json.dumps(item.get("extracted_data", {}), ensure_ascii=False),
                item.get("extraction_status", "Processado"), now,
            ),
        )
        row = conn.execute(
            "SELECT id FROM attachments WHERE message_db_id=? AND sha256=?",
            (item["message_db_id"], item["sha256"]),
        ).fetchone()
        return int(row["id"])


def list_attachments(search: str = "", extension: str = "Todos", limit: int = 500, *,
                     account: str | None = None, mailbox: str = "INBOX") -> list[dict[str, Any]]:
    scope, params = _scope(account, mailbox, "m.")
    clauses = [scope]
    if search.strip():
        term = f"%{search.strip()}%"
        clauses.append("(a.original_name LIKE ? OR m.subject LIKE ? OR a.extracted_text LIKE ? OR a.extracted_data LIKE ?)")
        params.extend([term, term, term, term])
    if extension != "Todos":
        clauses.append("lower(a.extension)=?"); params.append(extension.lower())
    where = " WHERE " + " AND ".join(clauses)
    with db_connection() as conn:
        rows = conn.execute(
            f"""SELECT a.*,m.subject,m.sender_name,m.sender_email,m.received_at,
                       m.id AS parent_message_id
                FROM attachments a JOIN messages m ON m.id=a.message_db_id
                {where} ORDER BY m.received_at DESC,a.id DESC LIMIT ?""",
            (*params, int(limit)),
        ).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        try:
            item["extracted_data"] = json.loads(item.get("extracted_data") or "{}")
        except json.JSONDecodeError:
            item["extracted_data"] = {}
        results.append(item)
    return results


def get_attachments_for_message(message_db_id: int) -> list[dict[str, Any]]:
    with db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM attachments WHERE message_db_id=? ORDER BY id", (message_db_id,)
        ).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        try:
            item["extracted_data"] = json.loads(item.get("extracted_data") or "{}")
        except json.JSONDecodeError:
            item["extracted_data"] = {}
        results.append(item)
    return results


def get_attachment(attachment_id: int) -> dict[str, Any] | None:
    with db_connection() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    try:
        item["extracted_data"] = json.loads(item.get("extracted_data") or "{}")
    except json.JSONDecodeError:
        item["extracted_data"] = {}
    return item


def save_ai_summary(message_db_id: int, summary: str) -> None:
    with db_connection() as conn:
        conn.execute(
            "UPDATE messages SET ai_summary=?, ai_analyzed_at=? WHERE id=?",
            (summary[:4000], datetime.now().astimezone().isoformat(timespec="seconds"), message_db_id),
        )

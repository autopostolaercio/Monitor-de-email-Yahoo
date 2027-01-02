"""Sincronização da caixa e dos documentos, compartilhada pelo painel e pelo agendador."""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

from . import storage
from .storage import (
    get_sync_state, save_sync_state, save_message, update_yahoo_read_status,
    refresh_yahoo_read_status, is_read_policy_applied, mark_read_policy_applied,
    record_sync_result,
)
from .yahoo_imap import YahooImapClient, MAILBOX, connection_lost
from .read_policy import should_mark_as_read, yahoo_read_status_label, should_apply_read_policy
from .document_processor import process_pending_attachments


@contextmanager
def sync_lock(address: str, *, skip_if_busy: bool = False):
    """O SQLite libera o bloqueio entre processos até em caso de encerramento abrupto."""
    key = hashlib.sha256(f"{address.strip().casefold()}:{MAILBOX}".encode()).hexdigest()
    lock = sqlite3.connect(storage.DATA_DIR / f"sync-{key}.lock", timeout=0)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                if skip_if_busy:
                    yield False
                    return
                raise SyncBusy("Já existe uma atualização em andamento para esta conta.") from exc
            raise
        yield True
    finally:
        lock.close()


class SyncBusy(RuntimeError):
    pass


class SyncDisconnected(RuntimeError):
    """O ciclo foi interrompido e os UIDs restantes ficam disponíveis para retomada."""


def sync_error_message(error: Exception | str) -> str:
    if connection_lost(error):
        return "O Yahoo encerrou a conexão. A fila será retomada na próxima sincronização."
    return str(error) or type(error).__name__


def _synchronize(
    address: str,
    password: str,
    initial_limit: int,
    manage_read_status: bool,
) -> tuple[int, int, list[str], int, int]:
    r"""Importa o lote inicial sem tocar nas flags e aplica a regra uma vez só em novos UIDs."""
    client = YahooImapClient(address, password)
    imported = 0
    errors: list[str] = []
    marked_read = 0
    marked_unread = 0
    try:
        client.connect(readonly=not manage_read_status)
        folder_version = client.uidvalidity
        reconnects = 0

        def imap_call(operation, *args, **kwargs):
            nonlocal reconnects
            for attempt in range(2):
                try:
                    return operation(*args, **kwargs)
                except Exception as exc:
                    if not connection_lost(exc):
                        raise
                    if attempt or reconnects >= 2:
                        raise SyncDisconnected(sync_error_message(exc)) from exc
                reconnects += 1
                client.close()
                try:
                    client.connect(readonly=not manage_read_status)
                except Exception as exc:
                    raise SyncDisconnected(f"Falha ao reconectar ao Yahoo. {sync_error_message(exc)}") from exc
                if client.uidvalidity != folder_version:
                    raise SyncDisconnected("A INBOX mudou durante a consulta. Sincronize novamente.")

        state = get_sync_state(address, MAILBOX)

        if state is None or str(state["uidvalidity"]) != str(client.uidvalidity):
            # Linha de base: mensagens que já estavam na caixa antes do monitor.
            # Elas são importadas para pesquisa, mas o status que o usuário definiu no Yahoo é preservado.
            all_uids = sorted(imap_call(client.search_all_uids))
            candidates = all_uids[-initial_limit:]
            baseline_uid = max(all_uids) if all_uids else 0
            last_uid = baseline_uid
        else:
            last_uid = int(state["last_uid"])
            stored_baseline = state.get("baseline_uid")
            baseline_uid = int(last_uid if stored_baseline is None or int(stored_baseline) < 0 else stored_baseline)
            new_uids = sorted(set(imap_call(client.search_uids_after, last_uid)))
            retries = state.get("failed_uids", [])
            if retries:
                done = storage.completed_imports(address, MAILBOX, folder_version, retries)
                retries = sorted(set(retries) - done - set(new_uids))
                if retries:
                    retries = sorted(imap_call(client.search_existing_uids, retries))
            # As mensagens recentes têm prioridade sobre o histórico de falhas.
            candidates = new_uids + retries

        if candidates:
            last_uid = max(last_uid, max(candidates))
        pending = set(candidates)

        def checkpoint():
            save_sync_state(
                address, MAILBOX, folder_version, last_uid, sorted(pending),
                state.get("last_sync") if state else None, baseline_uid=baseline_uid,
            )

        # Registra a janela antes do primeiro FETCH e salva o progresso em lotes.
        if candidates:
            checkpoint()
        for index, uid in enumerate(candidates, 1):
            message_db_id = None
            try:
                message = imap_call(client.fetch_message, uid)
                policy_enabled = manage_read_status and not message.get("review_reason")
                # A política fica pendente até o STORE ser confirmado pelo Yahoo.
                message["read_policy_applied"] = int(not (policy_enabled and uid > baseline_uid))
                message_db_id = save_message(message)
                apply_policy = policy_enabled and should_apply_read_policy(
                    uid, baseline_uid, is_read_policy_applied(message_db_id)
                )
                if apply_policy:
                    # Alta/Atenção ficam não lidas; Normal fica lida.
                    is_read = should_mark_as_read(message.get("priority", ""))
                    imap_call(client.set_seen, uid, is_read=is_read)
                    mark_read_policy_applied(message_db_id)
                    update_yahoo_read_status(message_db_id, yahoo_read_status_label(is_read))
                    if is_read:
                        marked_read += 1
                    else:
                        marked_unread += 1
                elif not policy_enabled and not is_read_policy_applied(message_db_id):
                    # Se a automação estiver desligada, não aplicar a regra retroativamente.
                    mark_read_policy_applied(message_db_id)

                imported += 1
                pending.remove(uid)
            except SyncDisconnected:
                checkpoint()
                raise
            except Exception as exc:
                if message_db_id is not None and manage_read_status:
                    update_yahoo_read_status(message_db_id, "Erro", str(exc))
                errors.append(f"UID {uid}: {str(exc)[:180]}")
            if index % 20 == 0 and index < len(candidates):
                checkpoint()

        checkpoint()
        unseen_uids = imap_call(client.search_unseen_uids)
        refresh_yahoo_read_status(address, MAILBOX, client.uidvalidity, unseen_uids)
        return imported, len(pending), errors[:5], marked_read, marked_unread
    finally:
        client.close()


def synchronize_and_process_documents(
    address: str, password: str, initial_limit: int, manage_read_status: bool = True,
    *, interval_minutes: int | None = None,
):
    with sync_lock(address, skip_if_busy=interval_minutes is not None) as acquired:
        if not acquired:
            return None
        if interval_minutes is not None and not sync_due(address, interval_minutes):
            return None
        try:
            imported, failed, errors, marked_read, marked_unread = _synchronize(
                address, password, initial_limit, manage_read_status
            )
            processed, saved, doc_errors = process_pending_attachments(address, password, limit=10)
        except Exception as exc:
            detail = sync_error_message(exc)
            record_sync_result(address, MAILBOX, detail)
            if connection_lost(exc):
                raise SyncDisconnected(detail) from exc
            raise
        errors_summary = list(errors)
        if doc_errors:
            errors_summary.append("Há falhas de anexos para consultar em Documentos.")
        record_sync_result(address, MAILBOX, " | ".join(errors_summary))
        return imported, failed, errors, processed, saved, doc_errors, marked_read, marked_unread


def process_documents(address: str, password: str, limit: int = 100):
    with sync_lock(address):
        return process_pending_attachments(address, password, limit=limit)


def sync_due(address: str, minutes: int) -> bool:
    state = get_sync_state(address, MAILBOX)
    return is_overdue((state or {}).get("last_sync"), minutes)


def is_overdue(timestamp: str | None, minutes: int) -> bool:
    if not timestamp:
        return True
    try:
        last = datetime.fromisoformat(timestamp)
        if last.tzinfo is None:
            last = last.astimezone()
        return datetime.now().astimezone() - last >= timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return True

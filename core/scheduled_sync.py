"""Executa um ciclo automático pelo Agendador de Tarefas do Windows."""
import sys

from .config import get_saved_password, load_config
from .storage import init_db, record_sync_result
from .yahoo_imap import MAILBOX
from .sync import sync_due, synchronize_and_process_documents


def main() -> int:
    config = load_config()
    if not config["auto_sync_enabled"]:
        return 0
    address = config["email"]
    init_db()
    interval = config["auto_sync_interval_minutes"]
    if address and not sync_due(address, interval):
        return 0
    password = get_saved_password(address) if address else None
    if not password:
        if address:
            record_sync_result(address, MAILBOX, "Credencial indisponível para a consulta agendada.")
        print("Configure a conta e salve a senha no painel.", file=sys.stderr)
        return 1
    try:
        result = synchronize_and_process_documents(
            address, password, config["initial_import_limit"],
            manage_read_status=config["auto_manage_read_status"],
            interval_minutes=interval,
        )
    except Exception as exc:
        print(f"Falha na sincronização ({type(exc).__name__}). Consulte a Visão geral.", file=sys.stderr)
        return 1
    if result is not None:
        imported, failed, _, _, saved, doc_errors, _, _ = result
        print(f"Mensagens importadas: {imported}. Documentos salvos: {saved}.")
        if failed or doc_errors:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

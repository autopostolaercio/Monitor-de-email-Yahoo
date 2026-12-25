"""Regras para sincronizar a prioridade local com o status lido/não lido do Yahoo."""


def should_mark_as_read(priority: str) -> bool:
    """Somente prioridade Normal é considerada não importante.

    Alta e Atenção permanecem não lidas; valores inesperados também ficam não lidos
    por segurança, em vez de serem marcados como lidos por engano.
    """
    return str(priority or "").strip() == "Normal"


def yahoo_read_status_label(is_read: bool) -> str:
    return "Lido" if is_read else "Não lido"



def should_apply_read_policy(uid: int, baseline_uid: int, already_applied: bool) -> bool:
    """Aplica a regra apenas a UIDs posteriores ao lote inicial e uma única vez."""
    return int(uid) > int(baseline_uid) and not bool(already_applied)

"""Classificação determinística e explicável de mensagens."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Classification:
    category: str
    priority: str
    reason: str
    suggested_action: str


def normalize(text: str) -> str:
    text = (text or "").lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip()


CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Notas fiscais e XML",
        (
            "nota fiscal", "nfe", "nf-e", "danfe", "xml", "chave de acesso",
            "manifestacao do destinatario", "carta de correcao", "cte", "ct-e",
        ),
    ),
    (
        "Fiscal e contábil",
        (
            "contabilidade", "contabil", "fiscal", "icms", "pis", "cofins",
            "sped", "efd", "dctfweb", "e-social", "esocial", "pgdas", "das",
            "simples nacional", "irpj", "csll", "inss", "fgts", "iss", "imposto",
            "apuracao", "declaracao", "obrigacao acessoria", "certidao negativa",
        ),
    ),
    (
        "Financeiro",
        (
            "boleto", "cobranca", "pagamento", "comprovante", "extrato", "pix",
            "fatura", "duplicata", "transferencia", "vencimento", "baixa bancaria",
            "conciliacao", "debito", "credito", "parcelamento",
        ),
    ),
    (
        "Fornecedores",
        (
            "fornecedor", "distribuidora", "combustivel", "combustiveis", "pedido",
            "cotacao", "orcamento", "entrega", "compra", "transportadora",
            "revenda", "lubrificante",
        ),
    ),
]

HIGH_PRIORITY_TERMS = (
    "urgente", "vencimento hoje", "vence hoje", "vencido", "em atraso",
    "atrasado", "prazo final", "prazo limite", "intimacao", "notificacao extrajudicial",
    "protesto", "negativacao", "bloqueio", "suspensao", "regularizar imediatamente",
    "multa", "juros por atraso", "corte do fornecimento", "ultimo aviso", "pagar hoje", "pagamento hoje", "vence amanha",
)

ATTENTION_TERMS = (
    "pendente", "pendencia", "providencia", "favor enviar", "favor encaminhar",
    "aguardamos", "solicitamos", "solicito", "necessario enviar", "documentacao",
    "retorno", "responder", "prazo", "vencimento", "guia para pagamento",
    "boleto", "cobranca", "pagar", "efetuar pagamento", "realizar pagamento",
)


def _matches(term: str, text: str) -> bool:
    return re.search(r"\b" + re.escape(normalize(term)) + r"\b", text) is not None


def classify_message(subject: str, sender: str, body: str) -> Classification:
    """Classifica e explica a regra acionada; não usa IA nem envia dados a terceiros."""
    text = normalize(" ".join((subject or "", sender or "", body or "")))

    category = "Outros"
    category_terms: list[str] = []
    for candidate, terms in CATEGORY_RULES:
        hits = [term for term in terms if _matches(term, text)]
        if hits:
            category = candidate
            category_terms = hits[:3]
            break

    high_hits = [term for term in HIGH_PRIORITY_TERMS if _matches(term, text)]
    attention_hits = [term for term in ATTENTION_TERMS if _matches(term, text)]

    if high_hits:
        priority = "Alta"
        priority_reason = "Termo de urgência/prazo identificado: " + ", ".join(high_hits[:3])
        action = "Verificar a mensagem e confirmar o prazo ou a providência solicitada."
    elif attention_hits:
        priority = "Atenção"
        priority_reason = "Possível cobrança, prazo ou solicitação: " + ", ".join(attention_hits[:3])
        action = "Conferir o conteúdo e avaliar se há alguma ação pendente."
    else:
        priority = "Normal"
        priority_reason = "Nenhum termo de urgência ou solicitação foi identificado pelas regras."
        action = "Apenas consultar e arquivar conforme a rotina da empresa."

    if category_terms:
        category_reason = f"Categoria identificada por: {', '.join(category_terms)}."
    else:
        category_reason = "Nenhuma regra específica de categoria foi acionada."

    return Classification(
        category=category,
        priority=priority,
        reason=f"{category_reason} {priority_reason}",
        suggested_action=action,
    )

"""Limpeza e resumo curto de conteúdo de e-mail para a interface local."""
from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser


class _VisibleTextParser(HTMLParser):
    """Extrai texto visível de HTML, ignorando CSS, scripts e metadados."""

    SKIP_TAGS = {"head", "style", "script", "noscript", "template", "svg", "iframe", "object"}
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    BLOCK_TAGS = {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
        "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
        "ol", "p", "section", "table", "td", "th", "tr", "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if self._skip_stack:
            if tag in self.SKIP_TAGS and tag not in self.VOID_TAGS:
                self._skip_stack.append(tag)
            return
        if tag in self.SKIP_TAGS:
            if tag not in self.VOID_TAGS:
                self._skip_stack.append(tag)
            return
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if not self._skip_stack and tag.lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_stack:
            if tag in self._skip_stack:
                # Remove the matching open ignored element and anything malformed inside it.
                index = len(self._skip_stack) - 1 - self._skip_stack[::-1].index(tag)
                del self._skip_stack[index:]
            return
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and data and data.strip():
            self.parts.append(data.strip())


def extract_visible_html(html: str) -> str:
    parser = _VisibleTextParser()
    try:
        parser.feed(html or "")
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        # Conservatively remove tags if the sender supplied malformed HTML.
        text = re.sub(r"(?is)<(style|script|head|noscript)\b[^>]*>.*?</\1\s*>", " ", html or "")
        text = re.sub(r"(?s)<[^>]*>", " ", text)
    return normalize_email_text(unescape(text))


def normalize_email_text(text: str) -> str:
    text = (text or "").replace("\xa0", " ").replace("\u200b", " ")
    text = re.sub(r"(?is)<(style|script)\b[^>]*>.*?</\1\s*>", " ", text)
    text = re.sub(r"(?s)<[^>]*>", " ", text)
    text = re.sub(r"/\*.*?\*/", " ", text)

    # Compatibilidade com prévias antigas em que o CSS já havia sido salvo como texto.
    css_markers = ("-webkit-box-sizing", "font-family:", "border-collapse:", "@media", "webkit-font-smoothing", "box-sizing:")
    if sum(marker in text.lower() for marker in css_markers) >= 2:
        body_start = re.search(
            r"\b(prezado(?:\(a\))?|prezada|olá|ola|bom dia|boa tarde|boa noite|comunicamos|informamos|notificamos|segue|senhores?)\b",
            text,
            flags=re.IGNORECASE,
        )
        if body_start:
            text = text[body_start.start():]
        else:
            return ""

    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n+ *", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()

    # Rodapés automáticos e avisos de não resposta não ajudam na triagem.
    footer_patterns = (
        r"\bnão responda a essa mensagem\b",
        r"\bnão responda a esta mensagem\b",
        r"\besta mensagem foi enviada automaticamente\b",
        r"\bpara cancelar (?:a )?inscrição\b",
        r"\bconfidencialidade desta mensagem\b",
    )
    lower = text.lower()
    for pattern in footer_patterns:
        match = re.search(pattern, lower)
        if match and match.start() > 80:
            text = text[:match.start()].rstrip(" .,-;:")
            lower = text.lower()

    # Não apresentar uma sequência extensa de estilos como se fosse o corpo do e-mail.
    if any(marker in lower for marker in css_markers) and len(text) < 500:
        return ""
    return text


def summarize_email(text: str, max_chars: int = 320) -> str:
    """Gera um resumo-extrato determinístico, sem IA ou envio externo de dados."""
    cleaned = normalize_email_text(text)
    if not cleaned:
        return "Resumo indisponível. Abra a mensagem no Yahoo para consultar o conteúdo completo."

    cleaned = re.sub(r"^(?:prezado(?:\(a\))?|prezada)\s+[^,]{1,100},\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(?:olá|ola)\s+[^,!]{1,60}[,!]\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bhttps?://\S+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "Resumo indisponível. Abra a mensagem no Yahoo para consultar o conteúdo completo."

    # Preferir até duas frases completas; se o texto não tiver pontuação, cortar por palavra.
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÀÂÃÉÊÍÓÔÕÚÜÇ0-9])", cleaned)
    selected = " ".join(sentences[:2]).strip()
    if len(selected) > max_chars:
        selected = selected[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return selected or "Resumo indisponível. Abra a mensagem no Yahoo para consultar o conteúdo completo."

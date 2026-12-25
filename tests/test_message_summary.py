import unittest

from core.message_summary import extract_visible_html, summarize_email, normalize_email_text


class MessageSummaryTests(unittest.TestCase):
    def test_extract_visible_html_ignores_styles_scripts_and_head(self):
        html = """<html><head><title>Title should not be shown</title>
        <style>body { font-family: Arial; } .main { color: red; }</style></head>
        <body><h1>Documentos vencidos</h1><p>Cartão CNPJ fora do prazo.</p>
        <script>window.secret = 'x';</script></body></html>"""
        text = extract_visible_html(html)
        self.assertIn("Documentos vencidos", text)
        self.assertIn("Cartão CNPJ fora do prazo", text)
        self.assertNotIn("font-family", text)
        self.assertNotIn("Title should not", text)
        self.assertNotIn("window.secret", text)

    def test_legacy_preview_with_css_is_cleaned(self):
        old = "/* GLOBAL reset */ * { -webkit-box-sizing: border-box; font-family: Arial; } body { color: black; } Prezado(a) AUTO POSTO, Comunicamos que o Cartão CNPJ venceu."
        cleaned = normalize_email_text(old)
        self.assertIn("Comunicamos que o Cartão CNPJ venceu", cleaned)
        self.assertNotIn("font-family", cleaned)

    def test_summary_is_short_and_drops_automatic_footer(self):
        body = "Prezado(a) Empresa, Comunicamos que o documento fiscal precisa ser atualizado. Por gentileza, acesse o portal para regularizar. Não responda a essa mensagem. Este e-mail foi enviado automaticamente."
        summary = summarize_email(body, max_chars=180)
        self.assertNotIn("Prezado", summary)
        self.assertNotIn("Não responda", summary)
        self.assertLessEqual(len(summary), 180)
        self.assertIn("documento fiscal", summary)

    def test_css_only_legacy_preview_does_not_show_styles(self):
        css = "/* reset */ body { font-family: Arial; } .main { border: none; } @media (max-width: 640px) { body { color: red; } }"
        self.assertIn("Resumo indisponível", summarize_email(css))


if __name__ == "__main__":
    unittest.main()

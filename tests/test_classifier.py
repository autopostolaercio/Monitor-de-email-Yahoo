import unittest
from core.classifier import classify_message


class ClassifierTests(unittest.TestCase):
    def test_invoice_category(self):
        result = classify_message("Envio de XML e NF-e", "fiscal@fornecedor.com", "Segue documento fiscal")
        self.assertEqual(result.category, "Notas fiscais e XML")

    def test_urgent_priority(self):
        result = classify_message("URGENTE: vence hoje", "financeiro@empresa.com", "Boleto com vencimento hoje")
        self.assertEqual(result.priority, "Alta")

    def test_normal_default(self):
        result = classify_message("Comunicado", "news@example.com", "Informativo mensal")
        self.assertEqual(result.priority, "Normal")
        self.assertEqual(result.category, "Outros")


if __name__ == "__main__":
    unittest.main()

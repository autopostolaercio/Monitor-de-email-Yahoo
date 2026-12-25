import unittest

from core.read_policy import should_mark_as_read, yahoo_read_status_label, should_apply_read_policy


class ReadPolicyTests(unittest.TestCase):
    def test_normal_is_marked_read(self):
        self.assertTrue(should_mark_as_read("Normal"))
        self.assertEqual(yahoo_read_status_label(True), "Lido")

    def test_high_and_attention_remain_unread(self):
        for priority in ("Alta", "Atenção"):
            with self.subTest(priority=priority):
                self.assertFalse(should_mark_as_read(priority))
        self.assertEqual(yahoo_read_status_label(False), "Não lido")

    def test_unknown_priority_defaults_to_unread_for_safety(self):
        self.assertFalse(should_mark_as_read("Desconhecida"))

    def test_initial_baseline_messages_never_receive_automatic_read_policy(self):
        for uid in (1, 50, 100):
            with self.subTest(uid=uid):
                self.assertFalse(should_apply_read_policy(uid, baseline_uid=100, already_applied=False))

    def test_new_message_receives_policy_once(self):
        self.assertTrue(should_apply_read_policy(101, baseline_uid=100, already_applied=False))
        self.assertFalse(should_apply_read_policy(101, baseline_uid=100, already_applied=True))

    def test_retry_of_old_message_does_not_receive_policy(self):
        self.assertFalse(should_apply_read_policy(90, baseline_uid=100, already_applied=False))


if __name__ == "__main__":
    unittest.main()

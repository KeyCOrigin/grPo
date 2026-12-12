import unittest

from data_pipeline.adapters.acebench import STEP_NOTICE, archive_text, archived_batches


class ACEBenchArchiveTest(unittest.TestCase):
    def test_preserves_batched_calls_and_step_notice(self):
        messages = [{"role": "user", "content": "Send a message"},
                    {"role": "assistant", "content": "[delete_message(message_id=4), send_message(message='Hi')]"},
                    {"role": "tool", "content": "status: True status: True"},
                    {"role": "tool", "content": STEP_NOTICE}]
        batch, = archived_batches(messages, allow_step_notice=True)
        self.assertEqual((batch["message_index"], batch["response_index"]), (1, 2))
        self.assertEqual([call["name"] for call in batch["calls"]], ["delete_message", "send_message"])
        self.assertEqual(batch["archived_response"], " ".join(archive_text({"status": True}) for _ in range(2)))
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            list(archived_batches(messages))

    def test_rejects_nonliteral_calls_and_unpaired_responses(self):
        for content in ("[get_products(merchant_name=another_call())]", "[obj.get_products()]", "[]"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                list(archived_batches([{"role": "assistant", "content": content}]))
        with self.assertRaisesRegex(ValueError, "lacks a response"):
            list(archived_batches([{"role": "assistant", "content": "[get_products('BBQ')]"}]))

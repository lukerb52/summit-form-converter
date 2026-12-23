import unittest

from ai_assistant import DataAssistant


class DataAssistantTests(unittest.TestCase):
    def setUp(self):
        self.ai = DataAssistant()

    def test_auto_clean(self):
        rows = [
            [" name ", "email", ""],
            [" Ada ", "ada@example.com", ""],
            [" Ada ", "ada@example.com", ""],
            ["", "", ""],
        ]
        self.assertEqual(
            self.ai.auto_clean(rows),
            [["Name", "Email", "Column 3"], ["Ada", "ada@example.com", ""]],
        )

    def test_field_detection(self):
        mapping = self.ai.map_fields(["Customer Name", "Email Address", "Order Total"])
        self.assertEqual(mapping["Customer Name"], "Full name")
        self.assertEqual(mapping["Email Address"], "Email")
        self.assertEqual(mapping["Order Total"], "Amount")

    def test_natural_language_sort(self):
        rows = [["Name"], ["Zoe"], ["Ada"]]
        result = self.ai.execute("sort by Name", rows)
        self.assertEqual(result.rows, [["Name"], ["Ada"], ["Zoe"]])
        self.assertTrue(result.changed)


if __name__ == "__main__":
    unittest.main()

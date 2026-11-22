"""The owner's note reaches the title writer, and an empty note is refused."""
import unittest
from unittest import mock
from clipforge import generate
from clipforge.research import prompts


class TestOwnerNote(unittest.TestCase):
    def test_note_in_prompt(self):
        p = prompts.metadata_prompt({"transcript": "x", "note": "Carry roasts the cop in Hindi"}, {}, [])
        self.assertIn("OWNER'S NOTE", p)
        self.assertIn("Carry roasts the cop in Hindi", p)
        self.assertNotIn("OWNER'S NOTE", prompts.metadata_prompt({"transcript": "x"}, {}, []))

    def test_empty_note_refused(self):
        with mock.patch.object(generate.store, "update") as up:
            with self.assertRaises(ValueError):
                generate.rewrite("c1", "   ")
            up.assert_not_called()


if __name__ == "__main__":
    unittest.main()

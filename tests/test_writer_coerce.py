"""Model answers wrapped in a list / a result key / a string are unwrapped; hopeless ones are rejected with a clear reason."""
import unittest
from clipforge.research import writer

OBJ = {"title_candidates": ["a", "b"], "selected_title": "a", "description": "d"}


class TestCoerce(unittest.TestCase):
    def test_unwraps(self):
        self.assertEqual(writer.coerce([OBJ]), OBJ)
        self.assertEqual(writer.coerce({"result": OBJ}), OBJ)
        self.assertEqual(writer.coerce({"answer": {"data": OBJ}}), OBJ)
        self.assertEqual(writer.coerce('{"selected_title": "a", "description": "d"}'), {"selected_title": "a", "description": "d"})
        self.assertEqual(writer.coerce(OBJ), OBJ)

    def test_list_of_titles(self):
        self.assertEqual(writer.coerce(["one", "two"])["selected_title"], "one")

    def test_hopeless_stays_and_is_explained(self):
        self.assertEqual(writer.coerce("I cannot help with that"), "I cannot help with that")
        meta, problems = writer.assemble("I cannot help with that", {}, {}, {}, [], [], {})
        self.assertIsNone(meta)
        self.assertIn("str", problems[0])
        self.assertIn("I cannot help", problems[0])
        meta, problems = writer.assemble([1, 2], {}, {}, {}, [], [], {})
        self.assertIsNone(meta)
        self.assertIn("list", problems[0])


class TestPlain(unittest.TestCase):
    def test_plain_characters(self):
        self.assertEqual(writer.plain("90‑degree “hello” it’s"), "90-degree \"hello\" it's")
        self.assertEqual(writer.plain({"a": ["x‑y"]}), {"a": ["x-y"]})
        self.assertEqual(writer.plain("one\n\ntwo  three"), "one\n\ntwo three")        # paragraphs are kept


if __name__ == "__main__":
    unittest.main()

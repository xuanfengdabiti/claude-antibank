import os
import tempfile
import unittest
from pathlib import Path

from client.fonts import clone_font, describe_clone, validate_clone


@unittest.skipUnless(os.name == "nt", "Windows font fixtures required")
class FontCloneTests(unittest.TestCase):
    def test_ttf_clone_changes_internal_names(self):
        source = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts" / "arial.ttf"
        if not source.exists():
            self.skipTest("arial.ttf not available")
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "cec_arial.ttf"
            clone_font(source, destination, "CEC Test Sans")
            validate_clone(destination)
            descriptions = describe_clone(destination)
            self.assertEqual(descriptions[0]["family"], "CEC Test Sans")
            self.assertNotEqual(source.read_bytes(), destination.read_bytes())

    def test_ttc_clone_preserves_collection(self):
        source = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts" / "msyh.ttc"
        if not source.exists():
            self.skipTest("msyh.ttc not available")
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "cec_msyh.ttc"
            descriptions = clone_font(source, destination, "CEC Test UI")
            self.assertGreaterEqual(len(descriptions), 1)
            validate_clone(destination)
            self.assertTrue(all(item["family"] == "CEC Test UI" for item in describe_clone(destination)))


if __name__ == "__main__":
    unittest.main()

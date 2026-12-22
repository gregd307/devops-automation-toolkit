import sys
import tempfile
import unittest

from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "bin")
)

import verify


class IntegrityTests(unittest.TestCase):

    def test_modified_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            file = directory / "test.txt"

            file.write_text("original")
            before = verify.scan_snapshot(directory)

            file.write_text("modified")
            after = verify.scan_snapshot(directory)

            self.assertNotEqual(before, after)

    def test_deleted_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            file = directory / "test.txt"

            file.write_text("original")
            before = verify.scan_snapshot(directory)

            file.unlink()
            after = verify.scan_snapshot(directory)

            self.assertNotEqual(before, after)

    def test_unchanged_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)

            (directory / "test.txt").write_text(
                "original"
            )

            self.assertEqual(
                verify.scan_snapshot(directory),
                verify.scan_snapshot(directory)
            )

    def test_added_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)

            before = verify.scan_snapshot(directory)

            (directory / "new.txt").write_text("new")

            after = verify.scan_snapshot(directory)

            self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main()

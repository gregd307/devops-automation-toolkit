import sys
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "bin")
)

import retention


class RetentionSafetyTests(unittest.TestCase):

    def test_safe_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            directory = root / "snapshots"
            directory.mkdir()

            names = [
                "2026-11-26_10-00-00-000001",
                "2026-11-26_11-00-00-000001",
                "2026-11-26_12-00-00-000001"
            ]

            for name in names:
                snapshot = directory / name
                snapshot.mkdir()
                (snapshot / "test.txt").write_text(name)

            partial = directory / ".partial-test"
            partial.mkdir()

            unrelated = directory / "manual-backup"
            unrelated.mkdir()

            latest = root / "latest"
            latest.symlink_to(directory / names[-1])

            with patch.object(retention, "verify_mount"):
                retention.process_stream(
                    "test", directory, apply=False
                )

                for name in names:
                    self.assertTrue(
                        (directory / name).exists()
                    )

                retention.process_stream(
                    "test", directory, apply=True
                )

            self.assertFalse(
                (directory / names[0]).exists()
            )

            self.assertFalse(
                (directory / names[1]).exists()
            )

            self.assertTrue(
                (directory / names[2]).exists()
            )

            self.assertTrue(partial.exists())
            self.assertTrue(unrelated.exists())
            self.assertTrue(latest.resolve().exists())

    def test_nested_mount_protection(self):
        output = (
            '{"filesystems": ['
            '{"target": "/test/snapshot/mounted"}'
            ']}'
        )

        with patch.object(
            retention.subprocess,
            "check_output",
            return_value=output
        ):
            with self.assertRaises(RuntimeError):
                retention.verify_no_nested_mounts(
                    Path("/test/snapshot")
                )

    def test_incomplete_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = (
                Path(temp).resolve() / "config-history"
            )

            directory.mkdir()

            complete = directory / (
                "2026-11-26_10-00-00-000000001"
            )

            incomplete = directory / (
                "2026-11-26_11-00-00-000000001"
            )

            complete.mkdir()
            incomplete.mkdir()

            for name in (
                "inventory.txt",
                "config-files.tar.gz",
                "file-list.txt"
            ):
                (complete / name).write_text("test")

            (incomplete / "inventory.txt").write_text(
                "test"
            )

            latest = directory / "latest"
            latest.symlink_to(complete)

            with patch.object(retention, "verify_mount"):
                retention.process_stream(
                    "test-config",
                    directory,
                    apply=True
                )

            self.assertTrue(complete.exists())
            self.assertTrue(incomplete.exists())


if __name__ == "__main__":
    unittest.main()

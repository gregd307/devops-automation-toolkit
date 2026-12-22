import datetime
import sys
import unittest

from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "bin")
)

import retention


class RetentionTests(unittest.TestCase):

    def test_calendar_retention(self):
        start = datetime.datetime(
            2026, 11, 26, 2, 0,
            tzinfo=retention.TZ
        )

        snapshots = []

        for day in range(120):
            stamp = start - datetime.timedelta(days=day)
            path = Path(f"snapshot-{day}")
            snapshots.append((path, stamp))

        keep = retention.select_retained(snapshots)

        self.assertIn(Path("snapshot-0"), keep)

        for day in range(7):
            self.assertIn(Path(f"snapshot-{day}"), keep)

        expected = {
            Path(f"snapshot-{day}")
            for day in (
                0, 1, 2, 3, 4, 5, 6,
                11, 18, 26, 57
            )
        }

        self.assertEqual(keep, expected)

        self.assertIn(Path("snapshot-26"), keep)
        self.assertIn(Path("snapshot-57"), keep)

        print("\nRetained simulated snapshots:")

        for path, stamp in snapshots:
            if path in keep:
                print(stamp.date(), path)

        print(f"Total retained: {len(keep)}")

    def test_same_day(self):
        start = datetime.datetime(
            2026, 11, 26, 12, 0,
            tzinfo=retention.TZ
        )

        snapshots = [
            (
                Path(f"snapshot-{i}"),
                start - datetime.timedelta(minutes=i)
            )
            for i in range(10)
        ]

        keep = retention.select_retained(snapshots)

        self.assertEqual(keep, {Path("snapshot-0")})


if __name__ == "__main__":
    unittest.main()

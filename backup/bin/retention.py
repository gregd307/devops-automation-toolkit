#!/usr/bin/env python3

import argparse
import datetime
import fcntl
import logging
import re
import shutil
import subprocess

from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

PROJECT = Path(__file__).resolve().parent.parent

with (PROJECT / "config/sources.yaml").open() as f:
    config = yaml.safe_load(f)

with (PROJECT / "config/policy.yaml").open() as f:
    policy = yaml.safe_load(f)

ROOT = Path(config["backup"]["root"])
UUID = config["backup"]["filesystem_uuid"]
RETENTION = policy["retention"]
TZ = ZoneInfo(policy["timezone"])

STREAMS = {
    "nas": ROOT / "node-worker-1/snapshots",
    "cnc": ROOT / "CNC/snapshots",
    "controller-config": ROOT / "node-controller/config-history",
    "nas-config": ROOT / "node-worker-1/config-history",
    "worker2-config": ROOT / "node-worker-2/config-history",
    "cnc-config": ROOT / "CNC/config-history",
}

PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})-(\d{6}|\d{9})$"
)


def verify_mount():
    actual = subprocess.check_output(
        ["findmnt", "-n", "-M", str(ROOT), "-o", "UUID"],
        text=True
    ).strip()

    if actual != UUID:
        raise RuntimeError("Incorrect backup filesystem")



def verify_no_nested_mounts(path):
    import json

    output = subprocess.check_output(
        ["findmnt", "--json", "--list", "-o", "TARGET"],
        text=True
    )

    mounts = json.loads(output)["filesystems"]

    for entry in mounts:
        target = Path(entry["target"])

        if target == path or path in target.parents:
            raise RuntimeError(
                f"Mounted filesystem inside snapshot: {target}"
            )


def snapshot_time(path):
    match = PATTERN.fullmatch(path.name)

    if not match:
        return None

    try:
        stamp = datetime.datetime.strptime(
            match.group(1),
            "%Y-%m-%d_%H-%M-%S"
        )

        stamp = stamp.replace(
            microsecond=int(match.group(2)[:6]),
            tzinfo=datetime.timezone.utc
        )

        return stamp.astimezone(TZ)

    except ValueError:
        return None


def select_retained(snapshots):
    keep = set()

    rules = [
        (
            RETENTION["daily"],
            lambda t: t.date()
        ),
        (
            RETENTION["weekly"],
            lambda t: tuple(t.isocalendar()[:2])
        ),
        (
            RETENTION["monthly"],
            lambda t: (t.year, t.month)
        ),
    ]

    for limit, bucket in rules:
        seen = set()

        for path, stamp in snapshots:
            period = bucket(stamp)

            if period in seen:
                continue

            if len(seen) >= limit:
                break

            seen.add(period)
            keep.add(path)

    return keep


def process_stream(name, directory, apply=False):
    logging.info("Processing %s", name)

    if not directory.exists():
        logging.info("No snapshot directory")
        return

    if directory.is_symlink():
        raise RuntimeError("Snapshot directory is a symlink")

    if directory.resolve() != directory.absolute():
        raise RuntimeError("Unexpected snapshot directory path")

    snapshots = []

    for path in directory.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue

        stamp = snapshot_time(path)

        if stamp is None:
            continue

        if directory.name == "config-history":
            required = (
                "inventory.txt",
                "config-files.tar.gz",
                "file-list.txt"
            )

            if not all(
                (path / name).is_file()
                and not (path / name).is_symlink()
                and (path / name).stat().st_size > 0
                for name in required
            ):
                logging.warning(
                    "PROTECTED incomplete configuration: %s",
                    path.name
                )
                continue

        snapshots.append((path, stamp))

    snapshots.sort(
        key=lambda item: (item[1].timestamp(), item[0].name),
        reverse=True
    )

    if not snapshots:
        logging.info("No completed snapshots")
        return

    latest = (
        directory.parent / "latest"
        if directory.name == "snapshots"
        else directory / "latest"
    )

    if not latest.is_symlink():
        raise RuntimeError("Missing latest snapshot link")

    protected = latest.resolve()
    candidates = {path for path, _ in snapshots}

    if protected not in candidates:
        raise RuntimeError("Invalid latest snapshot target")

    keep = select_retained(snapshots)

    keep.add(protected)
    keep.add(snapshots[0][0])

    for path, stamp in snapshots:
        if path in keep:
            logging.info("KEEP   %s", path.name)
            continue

        if not apply:
            logging.info("WOULD DELETE %s", path.name)
            continue

        verify_mount()

        if path.is_symlink() or path.resolve() != path:
            raise RuntimeError("Unsafe snapshot path")

        if path == latest.resolve():
            raise RuntimeError("Cannot remove latest snapshot")

        logging.info("DELETE %s", path.name)
        verify_no_nested_mounts(path)
        shutil.rmtree(path)

    logging.info(
        "%s: total=%d retained=%d expired=%d",
        name,
        len(snapshots),
        len(keep),
        len(snapshots) - len(keep)
    )


def main():
    parser = argparse.ArgumentParser(
        description="ForgeBackup snapshot retention"
    )

    parser.add_argument(
        "source",
        choices=["all", *STREAMS.keys()]
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply approved retention deletions"
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s"
    )

    try:
        verify_mount()

        if not RETENTION["enabled"]:
            raise RuntimeError("Retention is disabled")

        if args.apply and RETENTION["dry_run"]:
            raise RuntimeError("Policy requires dry-run mode")

        for key in ("daily", "weekly", "monthly"):
            value = RETENTION[key]

            if type(value) is not int or value < 1:
                raise RuntimeError("Invalid retention count")

        with (ROOT / ".forgebackup.lock").open("a") as lock:
            fcntl.flock(
                lock,
                fcntl.LOCK_EX | fcntl.LOCK_NB
            )

            selected = (
                STREAMS
                if args.source == "all"
                else {args.source: STREAMS[args.source]}
            )

            for name, directory in selected.items():
                verify_mount()
                process_stream(name, directory, args.apply)

    except Exception as exc:
        logging.error("Retention failed: %s", exc)
        raise SystemExit(1)


if __name__ == "__main__":
    main()

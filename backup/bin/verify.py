#!/usr/bin/env python3

import argparse
import datetime
import fcntl
import hashlib
import json
import logging
import os
import stat
import subprocess
import tarfile

from pathlib import Path

import yaml

PROJECT = Path(__file__).resolve().parent.parent

with (PROJECT / "config/sources.yaml").open() as f:
    config = yaml.safe_load(f)

ROOT = Path(config["backup"]["root"])
UUID = config["backup"]["filesystem_uuid"]

STREAMS = {
    "nas": ROOT / "node-worker-1/latest",
    "cnc": ROOT / "CNC/latest",
    "controller-config":
        ROOT / "node-controller/config-history/latest",
    "nas-config":
        ROOT / "node-worker-1/config-history/latest",
    "worker2-config":
        ROOT / "node-worker-2/config-history/latest",
    "cnc-config":
        ROOT / "CNC/config-history/latest",
}

os.umask(0o077)


def verify_mount():
    actual = subprocess.check_output(
        ["findmnt", "-n", "-M", str(ROOT), "-o", "UUID"],
        text=True
    ).strip()

    if actual != UUID:
        raise RuntimeError("Incorrect backup filesystem")


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as f:
        for chunk in iter(
            lambda: f.read(1024 * 1024), b""
        ):
            digest.update(chunk)

    return digest.hexdigest()


def scan_snapshot(directory):
    results = {}

    for path in sorted(directory.rglob("*")):
        relative = str(path.relative_to(directory))
        info = path.lstat()

        if stat.S_ISLNK(info.st_mode):
            results[relative] = {
                "type": "symlink",
                "target": os.readlink(path)
            }

        elif stat.S_ISREG(info.st_mode):
            results[relative] = {
                "type": "file",
                "size": info.st_size,
                "sha256": sha256(path)
            }

        elif stat.S_ISDIR(info.st_mode):
            results[relative] = {
                "type": "directory"
            }

        else:
            raise RuntimeError(
                f"Unsupported file type: {path}"
            )

    return results


def verify_archive(directory):
    archive = directory / "config-files.tar.gz"

    required = (
        "inventory.txt",
        "file-list.txt",
        "config-files.tar.gz"
    )

    for name in required:
        path = directory / name

        if (
            not path.is_file()
            or path.is_symlink()
            or path.stat().st_size == 0
        ):
            raise RuntimeError(
                f"Missing configuration file: {path}"
            )

    subprocess.run(
        ["gzip", "-t", str(archive)],
        check=True
    )

    with tarfile.open(archive, "r:gz") as tar:
        names = set(tar.getnames())

        for name in (
            "etc/fstab",
            "etc/hostname",
            "etc/hosts"
        ):
            if name not in names:
                raise RuntimeError(
                    f"Missing archive member: {name}"
                )

        for member in tar:
            if member.isfile():
                with tar.extractfile(member) as f:
                    while f.read(1024 * 1024):
                        pass

    logging.info("Configuration archive passed")


def verify_snapshot(name, link, create=False):
    verify_mount()

    if not link.is_symlink():
        raise RuntimeError(f"Missing latest link: {link}")

    directory = link.resolve(strict=True)

    expected = (
        link.parent
        if name.endswith("-config")
        else link.parent / "snapshots"
    )

    if directory.parent != expected.resolve():
        raise RuntimeError("Invalid snapshot location")

    if not directory.is_dir():
        raise RuntimeError("Invalid snapshot directory")

    if name.endswith("-config"):
        verify_archive(directory)

    manifests = ROOT / "manifests" / name
    manifests.mkdir(parents=True, exist_ok=True)

    manifest = manifests / (
        directory.name + ".json"
    )

    logging.info("Scanning %s", directory)

    files = scan_snapshot(directory)

    if manifest.exists():
        with manifest.open() as f:
            previous = json.load(f)

        if previous["files"] != files:
            raise RuntimeError(
                f"Integrity mismatch: {directory}"
            )

        logging.info(
            "PASS: %s (%d entries)",
            name,
            len(files)
        )

    elif create:
        data = {
            "source": name,
            "snapshot": directory.name,
            "created": datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat(),
            "files": files
        }

        temporary = manifest.with_suffix(".tmp")

        with temporary.open("w") as f:
            json.dump(data, f, indent=2)

        verify_mount()
        temporary.replace(manifest)

        logging.info(
            "BASELINE CREATED: %s (%d entries)",
            name,
            len(files)
        )

    else:
        raise RuntimeError(
            f"No integrity baseline for {name}"
        )


def verify_repositories():
    directory = ROOT / "node-controller/repositories"

    bundles = sorted(directory.glob("*.bundle"))

    if not bundles:
        raise RuntimeError("No repository bundles")

    for bundle in bundles:
        subprocess.run(
            ["git", "-C", str(PROJECT),
             "bundle", "verify", str(bundle)],
            check=True
        )

        logging.info("PASS: %s", bundle.name)


def main():
    parser = argparse.ArgumentParser(
        description="ForgeBackup integrity verification"
    )

    parser.add_argument(
        "source",
        choices=["all", "repositories", *STREAMS]
    )

    parser.add_argument(
        "--initialize",
        action="store_true",
        help="Create missing integrity baselines"
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s"
    )

    try:
        verify_mount()

        with (ROOT / ".forgebackup.lock").open("a") as lock:
            fcntl.flock(
                lock,
                fcntl.LOCK_EX | fcntl.LOCK_NB
            )

            if args.source == "all":
                for name, link in STREAMS.items():
                    verify_snapshot(
                        name, link, args.initialize
                    )

                verify_repositories()

            elif args.source == "repositories":
                verify_repositories()

            else:
                verify_snapshot(
                    args.source,
                    STREAMS[args.source],
                    args.initialize
                )

        logging.info("Integrity operation completed")

    except Exception as exc:
        logging.error(
            "Integrity verification failed: %s", exc
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()

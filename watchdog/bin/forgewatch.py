#!/usr/bin/env python3
"""ForgeWatch: Lightweight Pushover node and backup watchdog for Dark Factory."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def load_env_file(env_path: Path) -> dict[str, str]:
    """Load simple KEY=VALUE lines from an env file (ignoring comments/blanks)."""
    values: dict[str, str] = {}
    if not env_path.exists():
        raise FileNotFoundError(f"Pushover env file not found: {env_path}")

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def send_pushover(
    user_key: str,
    api_token: str,
    title: str,
    message: str,
    priority: int = 0,
    device: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Send a notification via the Pushover Messages API."""
    if not user_key or not api_token:
        raise ValueError("PUSHOVER_USER_KEY and PUSHOVER_API_TOKEN are required")
    if "replace_with_" in user_key or "replace_with_" in api_token:
        raise ValueError("Pushover credentials still contain placeholder values")

    payload: dict[str, str] = {
        "token": api_token,
        "user": user_key,
        "title": title[:250],
        "message": message[:1024],
        "priority": str(priority),
    }
    if device:
        payload["device"] = device
    # Priority 2 (Emergency) requires retry & expire parameters per Pushover API
    if priority == 2:
        payload["retry"] = "60"
        payload["expire"] = "3600"

    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(PUSHOVER_API_URL, data=encoded, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(body) if body else {}
        if resp.status != 200 or parsed.get("status") != 1:
            raise RuntimeError(f"Pushover API rejected message: status={resp.status} body={body}")
        return parsed


def tcp_probe(host: str, port: int, timeout: float = 3.0) -> bool:
    """Attempt a TCP connection to (host, port)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_node(
    node: dict[str, Any],
    timeout: float = 3.0,
    probe_fn: Callable[[str, int, float], bool] = tcp_probe,
) -> dict[str, Any]:
    """Check reachability using hostname first, then static IP fallback."""
    port = int(node.get("port", 22))
    hostname = node.get("hostname")
    ip = node.get("ip")

    mdns_ok = bool(hostname and probe_fn(hostname, port, timeout))
    if mdns_ok:
        return {"reachable": True, "via": hostname, "mdns_ok": True, "ip_ok": None}

    ip_ok = bool(ip and probe_fn(ip, port, timeout))
    if ip_ok:
        return {"reachable": True, "via": ip, "mdns_ok": False, "ip_ok": True}

    return {"reachable": False, "via": None, "mdns_ok": False, "ip_ok": False}


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {"nodes": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("nodes"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"nodes": {}}


def save_state_atomic(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".forgewatch-", suffix=".tmp", dir=str(state_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, state_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def run_check_cycle(
    config: dict[str, Any],
    state: dict[str, Any],
    notify_fn: Callable[[str, str, int], Any],
    probe_fn: Callable[[str, int, float], bool] = tcp_probe,
    now_fn: Callable[[], datetime] = utc_now,
) -> list[dict[str, Any]]:
    """Evaluate all configured nodes, update state in-place, and emit alerts."""
    monitor_name = config.get("monitor_name", socket.gethostname())
    threshold = max(1, int(config.get("failure_threshold", 2)))
    timeout = float(config.get("connect_timeout_seconds", 3.0))

    nodes_state = state.setdefault("nodes", {})
    now = now_fn()
    now_iso = now.isoformat()
    now_ts = now.timestamp()
    events: list[dict[str, Any]] = []

    for node in config.get("nodes", []):
        name = node["name"]
        role = node.get("role", "Dark Factory node")
        host_label = f"{node.get('hostname', '')} / {node.get('ip', '')}".strip(" /")

        entry = nodes_state.setdefault(
            name,
            {
                "status": "UP",
                "consecutive_failures": 0,
                "down_since": None,
                "down_since_ts": None,
                "last_seen": None,
                "last_checked": None,
            },
        )

        result = check_node(node, timeout=timeout, probe_fn=probe_fn)
        entry["last_checked"] = now_iso

        if result["reachable"]:
            prev_status = entry.get("status", "UP")
            down_since_ts = entry.get("down_since_ts")
            entry["consecutive_failures"] = 0
            entry["last_seen"] = now_iso

            if prev_status == "DOWN":
                downtime_str = (
                    format_duration(now_ts - float(down_since_ts))
                    if down_since_ts is not None
                    else "unknown"
                )
                title = f"[RECOVERED] {name} is back online"
                msg = (
                    f"{name} ({role}) recovered via {result['via']}.\n"
                    f"Downtime: {downtime_str}\n"
                    f"Monitor: {monitor_name}"
                )
                try:
                    notify_fn(title, msg, 0)
                    entry["status"] = "UP"
                    entry["down_since"] = None
                    entry["down_since_ts"] = None
                    events.append({"node": name, "event": "RECOVERED", "via": result["via"]})
                except Exception as exc:  # noqa: BLE001
                    events.append({"node": name, "event": "NOTIFY_ERROR", "error": str(exc)})
            else:
                entry["status"] = "UP"
        else:
            entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
            if entry.get("status", "UP") == "UP" and entry["consecutive_failures"] >= threshold:
                title = f"[DOWN] {name} is unreachable"
                msg = (
                    f"{name} ({role}) failed {entry['consecutive_failures']} consecutive checks.\n"
                    f"Target: {host_label}\n"
                    f"Last seen: {entry.get('last_seen') or 'never'}\n"
                    f"Monitor: {monitor_name}"
                )
                try:
                    notify_fn(title, msg, 1)
                    entry["status"] = "DOWN"
                    entry["down_since"] = now_iso
                    entry["down_since_ts"] = now_ts
                    events.append({"node": name, "event": "DOWN", "failures": entry["consecutive_failures"]})
                except Exception as exc:  # noqa: BLE001
                    events.append({"node": name, "event": "NOTIFY_ERROR", "error": str(exc)})

    return events


def make_notifier(env_path: Path, dry_run: bool = False) -> Callable[[str, str, int], Any]:
    if dry_run:
        def _dry(title: str, message: str, priority: int) -> dict[str, Any]:
            print(f"[DRY-RUN priority={priority}] {title}\n{message}\n")
            return {"status": 1, "dry_run": True}
        return _dry

    env = load_env_file(env_path)
    user_key = env.get("PUSHOVER_USER_KEY", "")
    api_token = env.get("PUSHOVER_API_TOKEN", "")
    device = env.get("PUSHOVER_DEVICE") or None

    def _send(title: str, message: str, priority: int) -> dict[str, Any]:
        return send_pushover(
            user_key=user_key,
            api_token=api_token,
            title=title,
            message=message,
            priority=priority,
            device=device,
        )

    return _send


def get_journal_tail(unit: str, lines: int = 6) -> str:
    try:
        proc = subprocess.run(
            ["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "cat"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip()
    except OSError:
        return ""


def cmd_check(args: argparse.Namespace) -> int:
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    state_path = Path(args.state)
    state = load_state(state_path)
    notifier = make_notifier(Path(args.env), dry_run=args.dry_run)
    events = run_check_cycle(config=config, state=state, notify_fn=notifier)
    save_state_atomic(state_path, state)
    print(json.dumps({"monitor": config.get("monitor_name"), "events": events, "state": state["nodes"]}))
    if any(e.get("event") == "NOTIFY_ERROR" for e in events):
        return 2
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    notifier = make_notifier(Path(args.env), dry_run=args.dry_run)
    message = args.message
    if args.journal_unit:
        tail = get_journal_tail(args.journal_unit)
        if tail:
            message = f"{message}\n\nRecent logs ({args.journal_unit}):\n{tail}"
    notifier(args.title, message, args.priority)
    print(f"Sent Pushover alert: {args.title}")
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    notifier = make_notifier(Path(args.env), dry_run=args.dry_run)
    host = socket.gethostname()
    title = f"[TEST] Dark Factory Alerts Active ({host})"
    message = f"Pushover alerting from {host} is configured and working.\nTime: {utc_now().isoformat()}"
    notifier(title, message, 0)
    print(f"Test alert sent from {host}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    default_env = str(Path.home() / ".config" / "forgewatch" / "pushover.env")
    default_state = str(Path.home() / ".local" / "state" / "forgewatch" / "state.json")

    parser = argparse.ArgumentParser(description="ForgeWatch Pushover watchdog")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check configured nodes and alert on state changes")
    p_check.add_argument("--config", required=True, help="Path to nodes JSON config")
    p_check.add_argument("--state", default=default_state, help="Path to persistent state JSON")
    p_check.add_argument("--env", default=default_env, help="Path to Pushover env file")
    p_check.add_argument("--dry-run", action="store_true", help="Print alerts instead of calling Pushover")
    p_check.set_defaults(func=cmd_check)

    p_notify = sub.add_parser("notify", help="Send a direct Pushover alert")
    p_notify.add_argument("--title", required=True, help="Notification title")
    p_notify.add_argument("--message", required=True, help="Notification body")
    p_notify.add_argument("--priority", type=int, default=1, choices=[-2, -1, 0, 1, 2])
    p_notify.add_argument("--journal-unit", default="", help="Optional systemd unit to attach recent log lines")
    p_notify.add_argument("--env", default=default_env, help="Path to Pushover env file")
    p_notify.add_argument("--dry-run", action="store_true")
    p_notify.set_defaults(func=cmd_notify)

    p_test = sub.add_parser("test", help="Send a live Pushover test notification")
    p_test.add_argument("--env", default=default_env, help="Path to Pushover env file")
    p_test.add_argument("--dry-run", action="store_true")
    p_test.set_defaults(func=cmd_test)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

"""Unit tests for ForgeWatch watchdog state transitions, configs, and Pushover formatting."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import forgewatch  # noqa: E402


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class ForgeWatchTests(unittest.TestCase):
    def test_configs_exclude_cnc_pi(self) -> None:
        for cfg_name in ("nodes-controller.json", "nodes-mirror.json"):
            cfg = json.loads((ROOT / "config" / cfg_name).read_text(encoding="utf-8"))
            names = [n["name"].lower() for n in cfg["nodes"]]
            hosts = [n.get("hostname", "").lower() for n in cfg["nodes"]]
            self.assertNotIn("isolated-host", names)
            self.assertNotIn("cnc", names)
            self.assertFalse(any("cnc" in h for h in hosts))

    def test_debounce_down_no_spam_and_recovery(self) -> None:
        cfg = {
            "monitor_name": "node-controller",
            "failure_threshold": 2,
            "connect_timeout_seconds": 1,
            "nodes": [
                {"name": "node-worker-1", "role": "NAS", "hostname": "node-worker-1.local", "ip": "192.0.2.11", "port": 22}
            ],
        }
        state: dict = {"nodes": {}}
        alerts: list[tuple[str, str, int]] = []
        clock = FakeClock()

        def notify(title: str, msg: str, priority: int) -> None:
            alerts.append((title, msg, priority))

        always_down = lambda host, port, timeout: False
        always_up = lambda host, port, timeout: True

        # Check 1: failure below threshold -> no alert
        events = forgewatch.run_check_cycle(cfg, state, notify, probe_fn=always_down, now_fn=clock)
        self.assertEqual(events, [])
        self.assertEqual(alerts, [])
        self.assertEqual(state["nodes"]["node-worker-1"]["status"], "UP")
        self.assertEqual(state["nodes"]["node-worker-1"]["consecutive_failures"], 1)

        # Check 2: reaches threshold -> DOWN alert (priority 1)
        clock.advance(120)
        events = forgewatch.run_check_cycle(cfg, state, notify, probe_fn=always_down, now_fn=clock)
        self.assertEqual(len(alerts), 1)
        self.assertIn("[DOWN] node-worker-1", alerts[0][0])
        self.assertEqual(alerts[0][2], 1)
        self.assertEqual(state["nodes"]["node-worker-1"]["status"], "DOWN")
        self.assertEqual(events[0]["event"], "DOWN")

        # Check 3: still down -> no duplicate alert
        clock.advance(120)
        events = forgewatch.run_check_cycle(cfg, state, notify, probe_fn=always_down, now_fn=clock)
        self.assertEqual(events, [])
        self.assertEqual(len(alerts), 1)

        # Check 4: recovers after 5 minutes -> RECOVERED alert (priority 0)
        clock.advance(300)
        events = forgewatch.run_check_cycle(cfg, state, notify, probe_fn=always_up, now_fn=clock)
        self.assertEqual(len(alerts), 2)
        self.assertIn("[RECOVERED] node-worker-1", alerts[1][0])
        self.assertIn("7m 0s", alerts[1][1])
        self.assertEqual(alerts[1][2], 0)
        self.assertEqual(state["nodes"]["node-worker-1"]["status"], "UP")
        self.assertEqual(events[0]["event"], "RECOVERED")

    def test_ip_fallback_when_mdns_fails(self) -> None:
        node = {"name": "node-worker-1", "hostname": "node-worker-1.local", "ip": "192.0.2.11", "port": 22}

        def probe(host: str, port: int, timeout: float) -> bool:
            return host == "192.0.2.11"

        res = forgewatch.check_node(node, probe_fn=probe)
        self.assertTrue(res["reachable"])
        self.assertEqual(res["via"], "192.0.2.11")
        self.assertFalse(res["mdns_ok"])
        self.assertTrue(res["ip_ok"])

    def test_notify_failure_retries_on_next_cycle(self) -> None:
        cfg = {
            "monitor_name": "node-controller",
            "failure_threshold": 1,
            "nodes": [{"name": "node-worker-1", "hostname": "node-worker-1.local", "ip": "192.0.2.11", "port": 22}],
        }
        state: dict = {"nodes": {}}
        should_fail = True

        def flaky_notify(title: str, msg: str, priority: int) -> None:
            if should_fail:
                raise OSError("temporary network outage")

        events = forgewatch.run_check_cycle(cfg, state, flaky_notify, probe_fn=lambda h, p, t: False)
        self.assertEqual(events[0]["event"], "NOTIFY_ERROR")
        # Must remain UP so next tick retries sending the DOWN alert
        self.assertEqual(state["nodes"]["node-worker-1"]["status"], "UP")

        should_fail = False
        events = forgewatch.run_check_cycle(cfg, state, flaky_notify, probe_fn=lambda h, p, t: False)
        self.assertEqual(events[0]["event"], "DOWN")
        self.assertEqual(state["nodes"]["node-worker-1"]["status"], "DOWN")

    def test_load_env_file_and_placeholder_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / "pushover.env"
            env_path.write_text(
                '# comment\nPUSHOVER_USER_KEY="ukey123"\nPUSHOVER_API_TOKEN=tok456\n',
                encoding="utf-8",
            )
            env = forgewatch.load_env_file(env_path)
            self.assertEqual(env["PUSHOVER_USER_KEY"], "ukey123")
            self.assertEqual(env["PUSHOVER_API_TOKEN"], "tok456")

        with self.assertRaises(ValueError):
            forgewatch.send_pushover("replace_with_user", "tok", "t", "m")

    def test_atomic_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "state.json"
            payload = {"nodes": {"node-worker-1": {"status": "DOWN", "consecutive_failures": 2}}}
            forgewatch.save_state_atomic(path, payload)
            loaded = forgewatch.load_state(path)
            self.assertEqual(loaded, payload)


if __name__ == "__main__":
    unittest.main()

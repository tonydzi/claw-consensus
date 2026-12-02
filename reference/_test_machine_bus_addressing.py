#!/usr/bin/env python3
"""Addressing: _resolve_stream must canonicalize case and reject unknown names (issue #15).

Run: python reference/_test_machine_bus_addressing.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.dirname(os.path.abspath(__file__))


def _write_registry(bus, machines):
    with open(os.path.join(bus, "machines.json"), "w", encoding="utf-8") as fh:
        json.dump({"machines": machines}, fh)


def _run_bus(bus, machine_key, args, check=False):
    env = os.environ.copy()
    env["MACHINE_BUS_DIR"] = bus
    env["MACHINE_KEY"] = machine_key
    env.pop("BUS_RAIL2_CMD", None)
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS, "machine_bus.py"), *args],
        capture_output=True, text=True, env=env, check=check,
    )


def _run_send_cli(bus, machine_key, target, msg):
    env = os.environ.copy()
    env["MACHINE_BUS_DIR"] = bus
    env["MACHINE_KEY"] = machine_key
    env.pop("BUS_RAIL2_CMD", None)
    return subprocess.run(
        [sys.executable, os.path.join(SCRIPTS, "bus_send.py"), target, msg],
        capture_output=True, text=True, env=env,
    )


class ResolveStreamAddressing(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.bus = self._td.name
        _write_registry(self.bus, {
            "HUB-1": {"label": "hub", "role": "leader", "capabilities": ["gpu"]},
            "LAPTOP-1": {"label": "laptop", "role": "follower", "capabilities": []},
        })

    def tearDown(self):
        self._td.cleanup()

    def test_wrong_case_uses_registry_spelling(self):
        # Compare via os.listdir so the assert is meaningful on case-insensitive FS too.
        r = _run_bus(self.bus, "HUB-1", ["send", "laptop-1", "hello lower"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        names = os.listdir(self.bus)
        self.assertIn("inbox-LAPTOP-1__from-HUB-1.md", names)
        self.assertNotIn("inbox-laptop-1__from-HUB-1.md", names)

    def test_unknown_target_exits_nonzero_and_warns(self):
        r = _run_bus(self.bus, "HUB-1", ["send", "LAPTOP-9", "hello typo"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        out = (r.stdout + r.stderr)
        self.assertIn("LAPTOP-9", out)
        self.assertIn("not in machines.json", out)
        self.assertIn("HUB-1", out)
        self.assertIn("LAPTOP-1", out)
        # No orphan mailbox for a name nobody owns.
        self.assertFalse(any(
            n.startswith("inbox-LAPTOP-9__from-") for n in os.listdir(self.bus)
        ))

    def test_unknown_rejected_by_bus_send_too(self):
        r = _run_send_cli(self.bus, "HUB-1", "LAPTOP-9", "hello typo")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not in machines.json", r.stdout + r.stderr)

    def test_no_registry_no_warning(self):
        os.remove(os.path.join(self.bus, "machines.json"))
        r = _run_bus(self.bus, "HUB-1", ["send", "LAPTOP-9", "bootstrap peer"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("not in machines.json", r.stdout + r.stderr)
        self.assertIn("inbox-LAPTOP-9__from-HUB-1.md", os.listdir(self.bus))

    def test_wrong_case_readable_once_by_canonical_machine(self):
        r = _run_bus(self.bus, "HUB-1", ["send", "laptop-1", "case fold deliver"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        peek = _run_bus(self.bus, "LAPTOP-1", ["read", "--peek"])
        self.assertEqual(peek.returncode, 0, peek.stdout + peek.stderr)
        self.assertIn("case fold deliver", peek.stdout)
        read1 = _run_bus(self.bus, "LAPTOP-1", ["read"])
        self.assertIn("case fold deliver", read1.stdout)
        read2 = _run_bus(self.bus, "LAPTOP-1", ["read"])
        self.assertIn("(no new messages for LAPTOP-1)", read2.stdout)
        self.assertNotIn("case fold deliver", read2.stdout)

    def test_all_and_cap_not_treated_as_machine_names(self):
        r_all = _run_bus(self.bus, "HUB-1", ["send", "ALL", "broadcast ok"])
        self.assertEqual(r_all.returncode, 0, r_all.stdout + r_all.stderr)
        self.assertNotIn("not in machines.json", r_all.stdout + r_all.stderr)
        r_cap = _run_bus(self.bus, "HUB-1", ["send", "@gpu", "cap ok"])
        self.assertEqual(r_cap.returncode, 0, r_cap.stdout + r_cap.stderr)
        self.assertIn("capability 'gpu'", r_cap.stdout)
        r_miss = _run_bus(self.bus, "HUB-1", ["send", "@nosuch", "cap miss"])
        self.assertEqual(r_miss.returncode, 0, r_miss.stdout + r_miss.stderr)
        self.assertIn("WARNING: no machine has this capability", r_miss.stdout)

    def test_bus_send_preserves_capability_address(self):
        # P1: bus_send must not rewrite @gpu -> cap-gpu before machine_bus resolve.
        r = _run_send_cli(self.bus, "LAPTOP-1", "@gpu", "cap via dual-send")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("not in machines.json", r.stdout + r.stderr)
        names = os.listdir(self.bus)
        self.assertTrue(
            any(n.startswith("inbox-cap-gpu__from-") for n in names),
            f"expected cap-gpu mailbox, got {names}; out={r.stdout + r.stderr}",
        )
        peek = _run_bus(self.bus, "HUB-1", ["read", "--peek"])
        self.assertIn("cap via dual-send", peek.stdout)

    def test_receiver_wrong_case_still_reads_canonical_direct(self):
        # P2: MACHINE_KEY case may differ from registry key; subscribe to registry spelling.
        r = _run_bus(self.bus, "HUB-1", ["send", "laptop-1", "case fold to lower me"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("inbox-LAPTOP-1__from-HUB-1.md", os.listdir(self.bus))
        who = _run_bus(self.bus, "laptop-1", ["whoami"])
        self.assertIn("LAPTOP-1", who.stdout)
        peek = _run_bus(self.bus, "laptop-1", ["read", "--peek"])
        self.assertEqual(peek.returncode, 0, peek.stdout + peek.stderr)
        self.assertIn("case fold to lower me", peek.stdout)
        self.assertIn("[DIRECT / LAPTOP-1]", peek.stdout)
        read1 = _run_bus(self.bus, "laptop-1", ["read"])
        self.assertIn("case fold to lower me", read1.stdout)
        read2 = _run_bus(self.bus, "laptop-1", ["read"])
        self.assertIn("(no new messages for laptop-1)", read2.stdout)
        scan = _run_bus(self.bus, "laptop-1", ["robot-scan"])
        # no TASK:/AUTHORIZATION in this message; just prove scan sees the stream file
        self.assertEqual(scan.returncode, 0, scan.stdout + scan.stderr)


if __name__ == "__main__":
    unittest.main()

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


def _fs_case_insensitive(directory):
    """True when names that differ only in case map to one file in this directory."""
    with tempfile.NamedTemporaryFile(prefix=".CaseProbe-", dir=directory) as fh:
        d, b = os.path.split(fh.name)
        return os.path.exists(os.path.join(d, b.swapcase()))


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

    def test_receiver_keeps_reading_the_legacy_typed_stream(self):
        # P2: mail queued in inbox-<MACHINE_KEY as typed>__ (old senders) must still be read.
        legacy = os.path.join(self.bus, "inbox-laptop-1__from-HUB-1.md")
        with open(legacy, "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 -> laptop-1  (t)  #m1\nlegacy spelling mail\n")
        who = _run_bus(self.bus, "laptop-1", ["whoami"])
        self.assertIn("LAPTOP-1", who.stdout)
        subscribed = who.stdout.split("subscribed streams =")[1]
        if _fs_case_insensitive(self.bus):
            # one mailbox under both spellings: a single subscription, so nothing is delivered twice
            self.assertIn("LAPTOP-1", subscribed)
        else:
            self.assertIn("laptop-1", subscribed)
        read1 = _run_bus(self.bus, "laptop-1", ["read"])
        self.assertIn("legacy spelling mail", read1.stdout)
        read2 = _run_bus(self.bus, "laptop-1", ["read"])
        self.assertNotIn("legacy spelling mail", read2.stdout)

    def test_list_on_another_machine_sees_wrong_case_receiver_as_read(self):
        # P2: markers and the remote `list` lookup must use the same reader name.
        r = _run_bus(self.bus, "HUB-1", ["send", "laptop-1", "list marker check"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = _run_bus(self.bus, "HUB-1", ["list"])
        self.assertIn("inbox-LAPTOP-1: NEW", before.stdout)
        _run_bus(self.bus, "laptop-1", ["read"])
        after = _run_bus(self.bus, "HUB-1", ["list"])
        self.assertIn("inbox-LAPTOP-1: read", after.stdout)

    def test_case_insensitive_bus_scans_one_mailbox_once(self):
        # P1: typed and registry spellings are one mailbox on a case-insensitive FS; no duplicate task ids,
        # and an id marked done before the upgrade (typed spelling) stays done.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 (t)  #m1\nTASK: one\n")
        code = ("import sys, hashlib; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: True; "
                "assert m._subscribed_streams()[:2] == ['LAPTOP-1', 'ALL'], m._subscribed_streams(); "
                "m.robot_scan()" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("--- TASK id="), 1, p.stdout)
        tid = p.stdout.split("id=")[1].split()[0]
        # mark the typed-spelling id done (pre-upgrade) and expect no resurfacing
        import hashlib
        raw = open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), encoding="utf-8").read()
        chunk = [c.strip() for c in raw.split("\n## ") if c.strip()][0]
        old = hashlib.md5(("laptop-1|HUB-1|" + chunk).encode("utf-8")).hexdigest()[:12]
        with open(os.path.join(self.bus, ".robot-done-laptop-1.log"), "w", encoding="utf-8") as fh:
            fh.write(old + "\n")
        p2 = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertNotIn("--- TASK", p2.stdout, p2.stdout)

    def test_case_insensitive_bus_finds_mail_under_the_typed_filename(self):
        # P1: with the aliases folded to the registry spelling, a file queued under the typed spelling
        # (inbox-laptop-1__from-*) must still be found even though glob matches case-sensitively.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-laptop-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 (t)  #m1\nTASK: queued before the upgrade\n")
        code = ("import sys; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: True; "
                "assert m._subscribed_streams()[:2] == ['LAPTOP-1', 'ALL'], m._subscribed_streams(); "
                "assert [s for s, _ in m._stream_sources('LAPTOP-1')] == ['HUB-1'], m._stream_sources('LAPTOP-1'); "
                "m.robot_scan()" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("--- TASK id="), 1, p.stdout)

    def test_marker_spelling_matches_what_a_case_sensitive_peer_lists(self):
        # P2: a case-insensitive receiver finds inbox-laptop-1__from-HUB-1.md through the registry
        # spelling LAPTOP-1. The marker must carry the on-disk spelling, or a case-sensitive peer's
        # `list` (which derives the stream from the file name) keeps showing the file as NEW.
        if _fs_case_insensitive(self.bus):
            self.skipTest("one spelling per file on a case-insensitive filesystem")
        with open(os.path.join(self.bus, "inbox-laptop-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 -> laptop-1  (t)  #m1\nlegacy spelling mail\n")
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env.pop("BUS_RAIL2_CMD", None)
        recv = ("import sys; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: True; m.read()" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", recv], capture_output=True, text=True,
                           env=dict(env, MACHINE_KEY="laptop-1"))
        self.assertIn("legacy spelling mail", p.stdout, p.stdout + p.stderr)
        self.assertIn(".read-laptop-1__laptop-1__src-HUB-1", os.listdir(self.bus))
        self.assertNotIn(".read-LAPTOP-1__LAPTOP-1__src-HUB-1", os.listdir(self.bus))
        after = _run_bus(self.bus, "HUB-1", ["list"])
        self.assertIn("inbox-laptop-1: read", after.stdout, after.stdout + after.stderr)
        again = subprocess.run([sys.executable, "-c", recv], capture_output=True, text=True,
                               env=dict(env, MACHINE_KEY="laptop-1"))
        self.assertNotIn("legacy spelling mail", again.stdout)

    def test_stalled_registry_does_not_block_the_send(self):
        # P1: a registry read that never returns must not hold the send before the rails run.
        if not hasattr(os, "mkfifo"):
            self.skipTest("needs a FIFO")
        os.remove(os.path.join(self.bus, "machines.json"))
        os.mkfifo(os.path.join(self.bus, "machines.json"))
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "HUB-1"
        env.pop("BUS_RAIL2_CMD", None)
        code = ("import sys; sys.path.insert(0, %r); import bus_send; bus_send.PREFLIGHT_TIMEOUT_S = 2; "
                "bus_send._send_file_rail = lambda t, m: (True, 'stub'); "
                "bus_send._send_chat_rail = lambda t, m: (None, 'stub'); "
                "sys.argv = ['bus_send.py', 'LAPTOP-1', 'hi']; sys.exit(bus_send.main())" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("did not finish", p.stdout)
        self.assertIn("DUAL-SEND", p.stdout)


    def test_completed_id_survives_the_registry_disappearing(self):
        # P1: robot-scan ids must not change when machines.json is deleted or unreadable.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## AUTHORIZATION from OWNER  (t)\nSCOPE: x\n")
        code = ("import sys; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: True; m.robot_scan()" % SCRIPTS)

        def scan():
            p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return p.stdout

        out = scan()
        self.assertIn("--- AUTHORIZATION id=", out)
        tid = out.split("id=")[1].split()[0]
        done = _run_bus(self.bus, "laptop-1", ["robot-done", tid])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("--- AUTHORIZATION", scan())
        os.remove(os.path.join(self.bus, "machines.json"))
        self.assertNotIn("--- AUTHORIZATION", scan())

    def test_queued_mail_stays_readable_when_the_registry_disappears(self):
        # On a case-sensitive bus, mail queued under the registry spelling must not vanish from
        # robot-scan once machines.json is gone and _canonical_me() falls back to the typed key.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 (t)  #m1\nTASK: queued while the registry existed\n")
        os.remove(os.path.join(self.bus, "machines.json"))
        code = ("import sys; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: False; "
                "assert 'LAPTOP-1' in m._subscribed_streams(), m._subscribed_streams(); "
                "m.robot_scan()" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("--- TASK id="), 1, p.stdout)

    def test_exact_case_source_discovery_does_not_follow_the_platform_glob(self):
        # On Windows glob.glob folds case even on a case-sensitive bus directory; both retained spellings
        # (typed and registry) would then select the same file and print each message twice.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 (t)  #m1\nTASK: queued once\n")
        os.remove(os.path.join(self.bus, "machines.json"))
        code = ("import sys, glob, fnmatch, os; sys.path.insert(0, %r); import machine_bus as m; "
                "m._bus_case_insensitive = lambda: False; "
                "d = os.path.dirname(os.path.join(m.BUS, 'x')); "
                "glob.glob = lambda pat: [os.path.join(d, n) for n in os.listdir(d) "
                "if fnmatch.fnmatch(n.lower(), os.path.basename(pat).lower())]; "
                "m.robot_scan()" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("--- TASK id="), 1, p.stdout)

    def test_case_probe_touches_the_synced_bus_once_per_process(self):
        # The bus is a synced folder: every probe is a create and a delete event on every machine.
        env = os.environ.copy()
        env["MACHINE_BUS_DIR"] = self.bus
        env["MACHINE_KEY"] = "laptop-1"
        env.pop("BUS_RAIL2_CMD", None)
        with open(os.path.join(self.bus, "inbox-LAPTOP-1__from-HUB-1.md"), "w", encoding="utf-8") as fh:
            fh.write("\n## MSG from HUB-1 -> LAPTOP-1  (t)  #m1\nhello\n")
        code = ("import sys, tempfile; sys.path.insert(0, %r); import machine_bus as m; "
                "calls = []; real = tempfile.mkstemp; "
                "tempfile.mkstemp = lambda *a, **k: (calls.append(1), real(*a, **k))[1]; "
                "m.read(peek=True); m.read(peek=True); m.lst(); "
                "print('PROBES=%%d' %% len(calls))" % SCRIPTS)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("PROBES=1", p.stdout)

if __name__ == "__main__":
    unittest.main()

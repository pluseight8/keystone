"""Rootless process, durability and acceptance contract tests for day_run.py."""

import copy
import errno
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import day_run as d
import full_ip_lab as lab
from netns_lab import child_pids

HERE = Path(__file__).resolve().parent


def sample(seconds=1):
    return {
        "traffic": {
            k: {"https_bytes": 2 << 20} for k in ("v4.knp.test", "v6.knp.test")
        },
        "status": {"initial": "Connected", "initial_external": "observed"},
        "service_observations": dict.fromkeys(
            ("tcp", "udp", "dns", "doh", "https", "https-bulk"), 1
        ),
        "underlay_capture_packets": 1,
        "plain_outer_service_packets": 0,
        "capture_dropped_packets": 0,
        "soak": {
            "seconds": seconds,
            "sets": 1,
            "tcp_echoes": 1,
            "udp_ipv4_echoes": 1,
            "udp_ipv6_echoes": 1,
            "started_at_utc": d.timestamp(),
            "finished_at_utc": d.timestamp(),
            "https_bytes": 1234,
            "peak_worker_rss_kib": 100,
            "worker_samples": 2,
            "peak_worker_threads": 1,
            "peak_worker_sockets": 1,
            "peak_worker_fds": 1,
            "peak_neighbors": 1,
            "udp_median_ms": 1.5,
            "udp_timeouts": 0,
            "peak_scheduler_bytes": 0,
            "worker_cpu_ms": 0,
            "sampled_knp_overhead_bytes": 0,
            "sampled_knp_path_maintenance_bytes": 0,
            "idle_intervals": 1,
            "relay_failovers": int(seconds >= 300),
            "worker_restarts": int(seconds >= 300),
            "first_verified_udp_after_fault_ms": {
                "relay_failovers": 20,
                "worker_restarts": 30,
            },
            "transit_policy_cycles": int(seconds >= 300),
            "observed_epoch_steps": 2,
            "induced_loss_periods": 0,
            "recovered_loss_periods": 0,
            "underlay_recovery_pending": False,
        },
    }


class HttpsObservations(unittest.TestCase):
    def test_partial_response_is_counted_once_and_kept_out_of_diagnostics(self):
        curl = ["curl", "--max-time", "22", "--cacert", "/private/fixture.pem"]
        failure = subprocess.CalledProcessError(28, curl, output=b"payload", stderr=b"details")
        with (
            patch.object(lab, "run", side_effect=failure) as transfer,
            patch.object(lab.time, "monotonic", side_effect=[2.0, 24.019]),
            self.assertRaises(RuntimeError) as caught,
        ):
            lab.fixture_https(curl, lab.NAME4, "/bulk")
        transfer.assert_called_once_with(*curl, f"https://{lab.NAME4}/bulk", capture_output=True)
        self.assertEqual(
            str(caught.exception),
            "HTTPS ipv4 bulk failed with curl exit 28 after 22.019 s and 7 response bytes",
        )
        self.assertTrue(caught.exception.__suppress_context__)

    def test_no_body_and_successful_ipv6_page(self):
        failure = subprocess.CalledProcessError(6, ["curl"])
        success = subprocess.CompletedProcess(["curl"], 0, stdout=lab.HTML)
        with patch.object(lab, "run", side_effect=[failure, success]) as transfer:
            with self.assertRaisesRegex(RuntimeError, "ipv6 page.*exit 6 .* 0 response bytes"):
                lab.fixture_https(["curl"], lab.NAME6, "/")
            self.assertIs(success, lab.fixture_https(["curl"], lab.NAME6, "/"))
        self.assertEqual(2, transfer.call_count)


class ProcessTests(unittest.TestCase):
    def test_children_from_every_thread(self):
        with tempfile.TemporaryDirectory() as work:
            proc = Path(work)
            for tid, children in [(7, "9 "), (8, "10 11 "), (12, "")]:
                task = proc / "7/task" / str(tid)
                task.mkdir(parents=True)
                (task / "children").write_text(children)
            self.assertCountEqual(child_pids(7, proc), [9, 10, 11])

    def test_without_proc_children(self):
        with tempfile.TemporaryDirectory() as work:
            proc = Path(work)
            (proc / "self").mkdir()
            (proc / "8").mkdir()  # Disappeared before reading stat.
            for pid, ppid in [(7, 1), (9, 7), (10, 9), (11, 7), (12, 17)]:
                path = proc / str(pid)
                path.mkdir()
                (path / "stat").write_bytes(
                    b"%d (nested) S 7 \xff\n) R %d 1 2 3\n" % (pid, ppid)
                )
            self.assertCountEqual(child_pids(7, proc), [9, 11])

    def test_real_child(self):
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                              stdin=subprocess.PIPE) as child:
            self.assertIn(child.pid, child_pids(os.getpid()))


class RunTests(unittest.TestCase):
    def test_loss_trial_requires_tc_before_creating_output(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / "trial"
            result = subprocess.run(
                [sys.executable, "-B", d.__file__, "--binary", sys.executable,
                 "--seconds", "300", "--output", output],
                env={**os.environ, "PATH": work}, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("requires tc", result.stderr)
            self.assertFalse(output.exists())


    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "output"
        self.fixture = self.root / "fixture.py"

    def prepare(self, code):
        self.fixture.write_text(
            """import fcntl,json,os,signal,subprocess,sys,time
from pathlib import Path
out=Path(sys.argv[sys.argv.index('--result')+1])
"""
            + code
        )

    def invoke(self, *, startup=2, stall=1):
        return d.supervise(
            Path("/bin/true"),
            self.out,
            1,
            fixture=self.fixture,
            startup=startup,
            stall=stall,
            poll=0.02,
            grace=0.08,
        )

    def test_receipt_rejects_duration_type_observer_and_missing_required_checks(self):
        original = sample(300)
        original["soak"].update(
            induced_loss_periods=1,
            recovered_loss_periods=1,
            last_underlay_recovery_ms=4,
            max_underlay_recovery_ms=4,
        )
        d.validate(original, 300, 305)
        for key, value in (
            ("seconds", 299.999),
            ("tcp_echoes", True),
            ("udp_ipv4_echoes", 0),
            ("udp_ipv6_echoes", 0),
            ("udp_median_ms", float("nan")),
            ("peak_worker_rss_kib", 0),
            ("idle_intervals", 0),
            ("worker_restarts", 0),
            ("recovered_loss_periods", 0),
            ("underlay_recovery_pending", True),
        ):
            with self.subTest(field=key):
                bad = copy.deepcopy(original)
                bad["soak"][key] = value
                with self.assertRaises(ValueError):
                    d.validate(bad, 300, 305)
        with self.assertRaises(ValueError):
            d.validate(original, 300, 299)
        for key, value in (
            ("capture_dropped_packets", 1),
            ("plain_outer_service_packets", 1),
            ("underlay_capture_packets", 0),
        ):
            with self.assertRaises(ValueError):
                d.validate({**original, key: value}, 300, 305)
        bad = sample(86400)
        bad["soak"]["observed_epoch_steps"] = 1
        with self.assertRaisesRegex(ValueError, "observed_epoch_steps"):
            d.validate(bad, 86400, 86420)

    def test_success_and_detect_corrupt_final_receipt(self):
        self.prepare(f"time.sleep(1.05); out.write_text({json.dumps(sample())!r})")
        self.assertEqual(self.invoke(), 0)
        record, code = d.status(self.out)
        self.assertEqual((record["status"], code), ("completed", 0))
        self.assertEqual(record["fixture_exit_code"], 0)
        (self.out / "mixed.json").unlink()
        cmd = [sys.executable, HERE / "day_run.py", "--status", "--output", self.out]
        self.assertEqual(
            subprocess.run(cmd, capture_output=True, check=False).returncode, 1
        )

    def test_bad_or_missing_result_and_child_exit(self):
        for i, body in enumerate(
            (
                "pass",
                "out.write_text('{')",
                "out.write_text('{}')",
                f"out.write_text({json.dumps(sample())!r})",
                "raise SystemExit(7)",
                "os.kill(os.getpid(),signal.SIGKILL)",
            )
        ):
            with self.subTest(fixture=body[:20]):
                self.out = self.root / f"output-{i}"
                self.prepare(body)
                self.assertNotEqual(self.invoke(), 0)
                final, code = d.status(self.out)
                self.assertEqual((final["status"], code), ("failed", 1))
                if i == 4:
                    self.assertEqual(final["fixture_exit_code"], 7)

    def test_startup_and_no_progress_watchdogs(self):
        for i, beat in enumerate(
            (
                "",
                """out.with_suffix(".status.json").write_text(json.dumps({"status":"running","planned_seconds":1,"elapsed_seconds":0}))""",
            )
        ):
            self.out = self.root / f"output-{i}"
            self.prepare(beat + "\ntime.sleep(10)\n")
            self.assertEqual(self.invoke(startup=0.4, stall=0.2), 1)
            final, _ = d.status(self.out)
            self.assertIn("watchdog", final["reason"])

    def test_late_poll_cannot_accept_new_progress_or_finished_child(self):
        # Delay only the supervisor after the first observed sample. The
        # child can advance its status or exit successfully in the meantime.
        original_sleep = time.sleep
        for finish in (False, True):
            self.out = self.root / f"late-{finish}"
            self.prepare(f"""
progress = out.with_suffix('.status.json')
for elapsed in (0, 1):
    staging = progress.with_suffix('.tmp')
    staging.write_text(json.dumps(dict(status='running', planned_seconds=1, elapsed_seconds=elapsed)))
    staging.replace(progress)
    if elapsed == 0:
        time.sleep(0.25)
time.sleep({0.8 if finish else 2.5})
out.write_text({json.dumps(sample())!r})
""")
            original_read = d.read_json
            def slow_read(path):
                result = original_read(path)
                if path.name == "mixed.status.json" and result["elapsed_seconds"] == 0:
                    original_sleep(1.3)
                return result

            with patch.object(d, "read_json", slow_read):
                self.assertEqual(self.invoke(stall=0.5), 1)
            final, _ = d.status(self.out)
            self.assertIn("watchdog", final["reason"])

    def test_no_reuse_of_unfinished_or_occupied_output(self):
        self.out.mkdir(mode=0o700)
        (self.out / "mixed.json").write_text(json.dumps(sample()))
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse((self.out / "lifecycle.json").exists())

    def test_terminal_write_failure_never_becomes_success(self):
        self.prepare(f"time.sleep(1.05); out.write_text({json.dumps(sample())!r})")
        real = d.durable

        def fail_final(path, rec):
            if rec["status"] == "completed":
                raise OSError(errno.ENOSPC, "simulated full volume")
            real(path, rec)

        with patch.object(d, "durable", fail_final), self.assertRaises(OSError):
            self.invoke()
        self.assertNotEqual(d.status(self.out)[1], 0)

    def test_full_output_volume_returns_nonzero(self):
        # The kernel enforces this real cap on new output files without exhausting the host.
        program = """import resource,signal,sys
signal.signal(signal.SIGXFSZ,signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE,(16,16))
import day_run
sys.exit(day_run.main())"""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                program,
                "--binary",
                "/bin/true",
                "--output",
                self.out,
                "--seconds",
                "1",
            ],
            cwd=HERE,
            check=False,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"failed", result.stderr)

    def test_legacy_and_boot_change(self):
        self.out.mkdir(mode=0o700)
        file = self.out / "lifecycle.json"
        d.durable(file, {"status": "running"})
        self.assertEqual(d.status(self.out)[0]["status"], "unverified")
        self.assertEqual(json.loads(file.read_text())["status"], "running")
        d.durable(
            file,
            {
                "status": "running",
                "schema": d.SCHEMA,
                "run_id": "fixture",
                "boot_fingerprint": "other",
            },
        )
        self.assertEqual(d.status(self.out)[0]["reason"], "boot changed")
        self.assertEqual(d.status(self.out)[0]["status"], "interrupted")

    def test_signals_and_detached_descendants(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=sig):
                self.out = self.root / f"output-{sig}"
                self.prepare("""child = "import fcntl,sys,time; f=open(sys.argv[1],'w');fcntl.flock(f,fcntl.LOCK_EX);f.write('alive'); f.flush();time.sleep(60)"
subprocess.Popen([sys.executable,'-c',child,str(out.parent/'descendant')],start_new_session=True)
signal.signal(signal.SIGTERM,signal.SIG_IGN)
time.sleep(60)""")
                command = """import sys,day_run as d
from pathlib import Path
sys.exit(d.supervise(Path('/bin/true'), Path(sys.argv[1]), 1, fixture=Path(sys.argv[2]),
                     startup=4,stall=1,poll=.02,grace=.08))"""
                with subprocess.Popen(
                    [sys.executable, "-c", command, self.out, self.fixture], cwd=HERE
                ) as p:
                    live = self.out / "descendant"
                    try:
                        until = time.monotonic() + 3
                        while not (live.exists() and live.read_text() == "alive"):
                            self.assertIsNone(p.poll())
                            self.assertLess(time.monotonic(), until)
                            time.sleep(0.02)
                        self.assertEqual(d.status(self.out)[1], d.RUNNING)
                        p.send_signal(sig)
                        self.assertNotEqual(p.wait(2), 0)
                    finally:
                        if p.poll() is None:
                            p.kill()
                with live.open() as f:
                    until = time.monotonic() + 2
                    while True:
                        try:
                            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            self.assertLess(
                                time.monotonic(),
                                until,
                                "detached descendant still holds its lock",
                            )
                            time.sleep(0.02)
                self.assertEqual(d.status(self.out)[0]["status"], "interrupted")

    def test_held_lock_with_expired_controller_lease(self):
        self.out.mkdir(mode=0o700)
        file = self.out / "lifecycle.json"
        d.durable(
            file,
            {
                "status": "running",
                "schema": d.SCHEMA,
                "last_tick_monotonic": time.monotonic() - 40,
            },
        )
        fd = os.open(self.out, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(d.status(self.out)[1], d.STALLED)
            self.assertEqual(json.loads(file.read_text())["status"], "running")
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()

"""Run the manifest entry in a local Node event fixture through the existing process job."""
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from quality_gate import child_environment, run_job


class EmbyGesturesContract(unittest.TestCase):
    def test_manifest_gesture_scenarios(self):
        with tempfile.TemporaryDirectory(prefix="avbd-gestures-") as folder:
            work = Path(folder)
            stdout, stderr = work / "node.stdout", work / "node.stderr"
            script = ROOT / "EmbyGestures/tests/gestures.test.cjs"
            code, state, reason = run_job(
                ["node.exe", "--test-reporter=tap", str(script)], work, child_environment(folder), 30, stdout, stderr
            )
            out, err = stdout.read_bytes(), stderr.read_bytes()
            print(f"Node exitCode={code} jobState={state} {reason}", flush=True)
            sys.stdout.buffer.write(out)
            sys.stdout.buffer.flush()
            sys.stderr.buffer.write(err)
            sys.stderr.buffer.flush()
            self.assertEqual((code, state), (0, None), reason)
            counts = {
                name.decode(): int(value)
                for name, value in re.findall(rb"^# (tests|pass|fail|cancelled|skipped|todo) (\d+)\r?$", out, re.M)
            }
            total = counts.get("tests", 0)
            self.assertGreaterEqual(total, 58)
            self.assertEqual(counts, dict(tests=total, **{"pass": total}, fail=0, cancelled=0, skipped=0, todo=0))

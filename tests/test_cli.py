import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CLI(unittest.TestCase):
    def test_real_subprocess_round_trip_and_diff(self):
        with tempfile.TemporaryDirectory(prefix="artifact fixture ") as tmp:
            root = Path(tmp)
            (root / "evidence.txt").write_bytes(b"synthetic one")
            def run(*args):
                return subprocess.run([sys.executable, "-m", "agent_artifact", *map(str, args)],
                                      cwd=ROOT, capture_output=True, timeout=10)
            a = run("create", "--root", root, "evidence.txt", "--label", "first")
            self.assertEqual(a.returncode, 0, a.stderr)
            a_path = root / "a.json"
            a_path.write_bytes(a.stdout)
            ok = run("verify", "--root", root, a_path)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(json.loads(ok.stdout)["verified"])
            (root / "evidence.txt").write_bytes(b"synthetic two")
            failed = run("verify", "--root", root, a_path)
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertFalse(json.loads(failed.stdout)["verified"])
            b = run("create", "--root", root, "--parent", json.loads(a.stdout)["manifest_id"],
                    "evidence.txt")
            self.assertEqual(b.returncode, 0, b.stderr)
            b_path = root / "b.json"
            b_path.write_bytes(b.stdout)
            diff = run("diff", a_path, b_path)
            self.assertEqual(diff.returncode, 0, diff.stderr)
            value = json.loads(diff.stdout)
            self.assertTrue(value["parent_matches"])
            self.assertEqual(len(value["changed"]), 1)

    def test_bad_paths_fail_without_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = subprocess.run([sys.executable, "-m", "agent_artifact", "create",
                                     "--root", tmp, "../private.txt"],
                                    cwd=ROOT, capture_output=True, timeout=10)
            self.assertEqual(output.returncode, 2)
            self.assertEqual(output.stdout, b"")
            self.assertIn(b"unsafe relative path", output.stderr)

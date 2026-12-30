import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackageReceipts(unittest.TestCase):
    def test_five_synthetic_cases_through_real_cli(self):
        run = subprocess.run([sys.executable, str(ROOT / "examples/package_receipts.py")],
                             cwd=ROOT, capture_output=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr)
        cases = {r["case"]: r for r in json.loads(run.stdout)}
        self.assertEqual(set(cases), {"exact", "timestamp", "mode", "drift", "extra"})
        for case, row in cases.items():
            self.assertEqual(row["exact_package_accepted"], case == "exact")
            self.assertEqual(row["same_member_paths_and_bytes"], case in ("exact", "timestamp", "mode"))
            self.assertEqual(row["encoded_mode_matches"], case != "mode")
            self.assertEqual(row["exact_inventory"], case != "extra")
            self.assertEqual(row["selected_members_verified"], case != "drift")
            self.assertEqual(row["package_verified"], case == "exact")
            self.assertEqual(row["package_manifest_id"], cases["exact"]["package_manifest_id"])
            self.assertEqual(row["member_manifest_id"], cases["exact"]["member_manifest_id"])
        self.assertEqual(len({r["package_sha256"] for r in cases.values()}), 5)

    def test_malformed_hash_rejected_even_with_recomputed_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.txt").write_bytes(b"synthetic\n")
            cmd = [sys.executable, "-m", "agent_artifact"]
            created = subprocess.run(cmd + ["create", "--root", str(root), "sample.txt"],
                                     cwd=ROOT, capture_output=True, timeout=15)
            self.assertEqual(created.returncode, 0, created.stderr)
            manifest = json.loads(created.stdout)
            manifest.pop("manifest_id")
            manifest["files"][0]["sha256"] = manifest["files"][0]["sha256"][:-2]
            canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            manifest["manifest_id"] = hashlib.sha256(canonical).hexdigest()
            path = root / "bad.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            rejected = subprocess.run(cmd + ["verify", "--root", str(root), str(path)],
                                      cwd=ROOT, capture_output=True, timeout=15)
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            self.assertIn(b"invalid file record", rejected.stderr)

"""A producer and verifier use isolated synthetic data, with no network."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import json
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory(prefix="artifact demo ") as tmp:
        base = Path(tmp)
        original = base / "producer"
        handoff = base / "verifier"
        shutil.copytree(ROOT / "examples" / "demo", original)
        shutil.copytree(original, handoff)
        def command(*args, expected=0):
            run = subprocess.run([sys.executable, "-m", "agent_artifact", *map(str,args)],
                                 cwd=ROOT, capture_output=True, timeout=10)
            if run.returncode != expected:
                raise RuntimeError(run.stderr.decode("utf-8", errors="replace"))
            return run.stdout
        v1 = base / "v1.json"
        v1.write_bytes(command("create", "--root", original, "--label", "synthetic-v1",
                               "result.json", "notes.txt"))
        assert json.loads(command("verify", "--root", handoff, v1))["verified"]
        (handoff / "result.json").write_bytes(b'{"passed":false}\n')
        rejected = json.loads(command("verify", "--root", handoff, v1, expected=1))
        assert not rejected["verified"]
        (original / "notes.txt").write_text("Reviewed synthetic count.\n", encoding="utf-8")
        v2 = base / "v2.json"
        v2.write_bytes(command("create", "--root", original, "--label", "synthetic-v2",
                               "--parent", json.loads(v1.read_bytes())["manifest_id"],
                               "result.json", "notes.txt"))
        delta = json.loads(command("diff", v1, v2))
        assert delta["parent_matches"] and [r["path"] for r in delta["changed"]] == ["notes.txt"]
        print("PASS: exact handoff, corrupted-copy rejection, revision comparison")


if __name__ == "__main__":
    main()

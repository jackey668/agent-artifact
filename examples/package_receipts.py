"""Synthetic package-vs-member receipts; never accepts or extracts outside archives."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = {
    "demo/LICENSE": b"Synthetic demo only.\n",
    "demo/SKILL.md": b"version: 0.2.0\n",
    "demo/relay.txt": b"synthetic logic A\n",
}


def command(*args, expected=0):
    proc = subprocess.run([sys.executable, "-m", "agent_artifact", *map(str, args)],
                          cwd=ROOT, capture_output=True, timeout=15)
    if proc.returncode != expected:
        raise RuntimeError(f"expected exit {expected}, got {proc.returncode}: {proc.stderr!r}")
    return proc.stdout


def build(path, *, date=(2026, 1, 1, 0, 0, 0), mode=0o644, drift=False, extra=False):
    contents = dict(MEMBERS)
    if drift:
        contents["demo/relay.txt"] = b"synthetic logic B\n"
    if extra:
        contents["demo/extra.txt"] = b"undeclared\n"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, body in sorted(contents.items()):
            info = zipfile.ZipInfo(name, date_time=date)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (mode if name == "demo/relay.txt" else 0o644)) << 16
            archive.writestr(info, body)


def read_fixture(path, root):
    # Only this script's own tiny fixtures. No extract/extractall, no member-derived paths.
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        inventory = len(names) == len(MEMBERS) and set(names) == set(MEMBERS)
        modes = {}
        for name in MEMBERS:
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(name))
            modes[name] = (archive.getinfo(name).external_attr >> 16) & 0o777
    return inventory, modes


def run_demo(base):
    variants = {"exact": {}, "timestamp": {"date": (2026, 1, 2, 0, 0, 0)},
                "mode": {"mode": 0o755}, "drift": {"drift": True}, "extra": {"extra": True}}
    fixtures = {}
    for case, options in variants.items():
        package = base / case / "package"
        member_root = base / case / "members"
        package.mkdir(parents=True)
        path = package / "skill.zip"
        build(path, **options)
        inventory, modes = read_fixture(path, member_root)
        fixtures[case] = (package, member_root, inventory, modes)
    package, members, _, original_modes = fixtures["exact"]
    package_manifest = base / "package.json"
    member_manifest = base / "members.json"
    package_manifest.write_bytes(command("create", "--root", package, "skill.zip"))
    member_manifest.write_bytes(command("create", "--root", members, *MEMBERS))
    package_id = json.loads(package_manifest.read_bytes())["manifest_id"]
    member_id = json.loads(member_manifest.read_bytes())["manifest_id"]
    records = []
    for case, (package, members, inventory, modes) in fixtures.items():
        package_ok = case == "exact"
        member_ok = case != "drift"
        pkg = json.loads(command("verify", "--root", package, package_manifest, expected=0 if package_ok else 1))
        mem = json.loads(command("verify", "--root", members, member_manifest, expected=0 if member_ok else 1))
        if pkg["verified"] != package_ok or mem["verified"] != member_ok:
            raise AssertionError(case)
        records.append({"case": case, "package_manifest_id": package_id,
                        "member_manifest_id": member_id, "package_verified": pkg["verified"],
                        "selected_members_verified": mem["verified"], "exact_inventory": inventory,
                        "encoded_mode_matches": modes == original_modes,
                        "package_sha256": hashlib.sha256((package / "skill.zip").read_bytes()).hexdigest(),
                        "exact_package_accepted": pkg["verified"] and mem["verified"] and inventory,
                        "same_member_paths_and_bytes": mem["verified"] and inventory})
    return records


def main():
    with tempfile.TemporaryDirectory(prefix="artifact package demo ") as directory:
        print(json.dumps(run_demo(Path(directory)), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

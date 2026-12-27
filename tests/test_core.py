import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_artifact.core import (
    ArtifactError, canonical, create_manifest, diff_manifests, hash_file,
    portable_path, read_manifest, validate_manifest, verify_manifest,
)


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "nested").mkdir()
        (self.root / "nested" / "结果.txt").write_bytes("你好\n".encode("utf-8"))
        (self.root / "data.bin").write_bytes(b"first\x00")

    def make(self, *paths, **kwargs):
        return create_manifest(self.root, paths or ("data.bin", "nested/结果.txt"), **kwargs)

    def test_deterministic_and_path_order(self):
        a = self.make("nested/结果.txt", "data.bin", label="draft")
        b = self.make("data.bin", "nested/结果.txt", label="draft")
        self.assertEqual(a, b)
        self.assertEqual([r["path"] for r in a["files"]], ["data.bin", "nested/结果.txt"])
        self.assertEqual(a["files"][0]["sha256"], hashlib.sha256(b"first\x00").hexdigest())
        self.assertEqual(a["files"][0]["size"], 6)
        self.assertEqual(a["manifest_id"], hashlib.sha256(canonical(
            {k:v for k,v in a.items() if k != "manifest_id"})).hexdigest())

    def test_no_implicit_files_and_no_mtime_binding(self):
        a = self.make("data.bin")
        (self.root / "extra.txt").write_text("not selected", encoding="utf-8")
        os.utime(self.root / "data.bin", (100, 100))
        self.assertEqual(a, self.make("data.bin"))
        self.assertTrue(verify_manifest(self.root, a)["verified"])

    def test_verify_changed_same_size_and_missing(self):
        a = self.make()
        (self.root / "data.bin").write_bytes(b"other\x00")
        (self.root / "nested" / "结果.txt").unlink()
        result = verify_manifest(self.root, a)
        self.assertFalse(result["verified"])
        self.assertEqual([x["status"] for x in result["files"]], ["changed", "unreadable"])

    def test_manifest_tampering(self):
        a = self.make()
        a["files"][0]["size"] += 1
        with self.assertRaisesRegex(ArtifactError, "identity"):
            validate_manifest(a)

    def test_bool_size_rejected(self):
        a = self.make()
        a["files"][0]["size"] = True
        with self.assertRaisesRegex(ArtifactError, "file record"):
            validate_manifest(a)

    def test_invalid_paths(self):
        for unsafe in ("/etc/passwd", "../secret", "a/../secret", "a//b", "./a", "a/",
                       "C:/temp/a", "a\\b", "a:stream", "NUL.txt", "COM1", "CON .txt", "LPT².txt", "x.",
                       "x ", "foo\x00", "a\u202e", "e\u0301.txt", "a?"):
            with self.subTest(path=unsafe), self.assertRaises(ArtifactError):
                portable_path(unsafe)

    def test_path_collisions_and_duplicates(self):
        for paths in [("data.bin", "data.bin"), ("Data.bin", "data.bin"),
                      ("A/x", "a/y"), ("a", "a/b")]:
            with self.subTest(paths=paths), self.assertRaises(ArtifactError):
                self.make(*paths)

    def test_symlink_file_and_directory(self):
        try:
            (self.root / "link").symlink_to(self.root / "data.bin")
            (self.root / "dirlink").symlink_to(self.root / "nested", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink support unavailable")
        for path in ("link", "dirlink/结果.txt"):
            with self.subTest(path=path), self.assertRaises(ArtifactError):
                self.make(path)
        with self.assertRaises(ArtifactError):
            create_manifest(self.root / "dirlink", ["结果.txt"])
        a = self.make("data.bin")
        (self.root / "data.bin").unlink()
        (self.root / "data.bin").symlink_to(self.root / "link")
        self.assertFalse(verify_manifest(self.root, a)["verified"])

    def test_directory_not_file(self):
        with self.assertRaises(ArtifactError):
            self.make("nested")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_fifo_rejected(self):
        os.mkfifo(self.root / "pipe")
        with self.assertRaises(ArtifactError):
            self.make("pipe")

    def test_unstable_file(self):
        import agent_artifact.core as core
        real = core._signature
        signatures = iter([(0,)] * 1 + [(1,)])
        with patch.object(core, "_signature", side_effect=lambda _: next(signatures, real(_))):
            with self.assertRaises(ArtifactError):
                hash_file(self.root, "data.bin")

    def test_exact_bytes_portable_manifest_and_crlf_rejection(self):
        f = self.root / "portable.txt"
        f.write_bytes(b"first\nsecond\n")
        a = self.make("portable.txt", label="portable-fixture")
        self.assertEqual(a["manifest_id"], "d6dfdd6ef7bad73f7632e175d49fdda9bfc83bff6321e9deb94139c6f5f0873f")
        self.assertTrue(verify_manifest(self.root, a)["verified"])
        f.write_bytes(b"first\r\nsecond\r\n")
        self.assertEqual(verify_manifest(self.root, a)["files"][0]["status"], "changed")

    @unittest.skipUnless(os.name == "nt", "Windows handle check")
    def test_windows_open_after_rewrite_and_utime(self):
        f = self.root / "data.bin"
        for data in (b"first", b"other", b"new size"):
            f.write_bytes(data)
            os.utime(f, (100, 100))
            manifest = self.make("data.bin")
            self.assertEqual(manifest["files"][0]["sha256"], hashlib.sha256(data).hexdigest())
            self.assertTrue(verify_manifest(self.root, manifest)["verified"])

    def test_diff_parent_and_content(self):
        a = self.make()
        (self.root / "data.bin").write_bytes(b"updated")
        (self.root / "new.txt").write_bytes(b"new")
        b = self.make("data.bin", "new.txt", parent=a["manifest_id"])
        d = diff_manifests(a, b)
        self.assertTrue(d["parent_matches"])
        self.assertEqual([x["path"] for x in d["removed"]], ["nested/结果.txt"])
        self.assertEqual([x["path"] for x in d["added"]], ["new.txt"])
        self.assertEqual([x["path"] for x in d["changed"]], ["data.bin"])
        self.assertFalse(diff_manifests(a, self.make("data.bin"))["parent_matches"])
        self.assertEqual(diff_manifests(a, a)["unchanged"], ["data.bin", "nested/结果.txt"])

    def test_strict_json(self):
        p = self.root / "bad.json"
        for raw in (b'{"schema":1,"schema":2}', b'\xff', b'{"x":NaN}', b'{}', b'[1]', b'{"x":' + b'9'*5000 + b'}'):
            with self.subTest(raw=raw[:30]):
                p.write_bytes(raw)
                with self.assertRaises(ArtifactError):
                    read_manifest(p)

    def test_invalid_metadata(self):
        for kwargs in ({"label": ""}, {"label": "\nabc"}, {"label":"a"*257}, {"parent":"bad"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ArtifactError):
                self.make(**kwargs)

    def test_roundtrip_and_size_limit(self):
        a = self.make()
        p = self.root / "manifest.json"
        p.write_bytes(canonical(a))
        self.assertEqual(read_manifest(p), a)
        with patch("agent_artifact.core.MAX_MANIFEST_BYTES", 10):
            with self.assertRaisesRegex(ArtifactError, "size limit"):
                read_manifest(p)


if __name__ == "__main__":
    unittest.main()

"""Complete scan semantics, without packaging's independent venv setup."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_packaging import environment_manifest


def reference_manifest(folder):
    result = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            result[name] = ("symlink", os.readlink(path))
        elif path.is_file():
            result[name] = ("file", path.read_bytes())
    return result


class EnvironmentManifestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="xhh-manifest-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.root = self.work / "root"
        self.root.mkdir()

    def assert_equivalent(self):
        self.assertEqual(environment_manifest(self.root), reference_manifest(self.root))

    def test_topology_and_fresh_full_bytes(self):
        (self.root / "nested" / "empty").mkdir(parents=True)
        files = {".hidden": b"hidden", "nested/Unicode-\u6d4b\u8bd5": b"\x00\xff", "file": b"first"}
        for name, content in files.items():
            (self.root / name).write_bytes(content)
        os.link(self.root / "file", self.root / "hardlink")
        original_read = Path.read_bytes
        reads = []

        def read(path):
            content = original_read(path)
            reads.append((path.relative_to(self.root).as_posix(), content))
            return content

        with patch.object(Path, "read_bytes", read):
            first = environment_manifest(self.root)
            second = environment_manifest(self.root)
        self.assertEqual(first, reference_manifest(self.root))
        self.assertEqual(second, first)
        self.assertEqual(len(reads), 2 * len(first))
        self.assertEqual(sum(len(content) for _, content in reads),
                         2 * sum(len(value[1]) for value in first.values()))
        (self.root / "file").write_bytes(b"changed\x00")
        (self.root / ".hidden").unlink()
        (self.root / "extra").write_bytes(b"extra")
        self.assert_equivalent()
        self.assertNotEqual(environment_manifest(self.root), first)

    def test_empty_missing_and_file_roots(self):
        self.assert_equivalent()
        self.assertEqual(environment_manifest(self.root / "missing"), {})
        file = self.root / "file"
        file.write_bytes(b"content")
        self.assertEqual(environment_manifest(file), reference_manifest(file))

    def test_symlinks_are_recorded_and_not_traversed(self):
        (self.root / "nested").mkdir()
        (self.root / "file").write_bytes(b"content")
        links = [("file-link", "file", False), ("dir-link", "nested", True),
                 ("dangling", "missing", False), ("nested/cycle", "..", True)]
        for name, target, directory in links:
            try:
                (self.root / name).symlink_to(target, target_is_directory=directory)
            except (OSError, NotImplementedError) as error:
                self.skipTest(f"native symlink creation unavailable: {type(error).__name__}")
        self.assert_equivalent()
        manifest = environment_manifest(self.root)
        for name, target, _ in links:
            self.assertEqual(manifest[name], ("symlink", target))
        self.assertFalse(any(name.startswith(("dir-link/", "nested/cycle/")) for name in manifest))

    @unittest.skipUnless(os.name == "nt", "native Windows junction API")
    def test_junction_matches_reference_and_cycle_is_rejected(self):
        target = self.work / "target"
        target.mkdir()
        (target / "file").write_bytes(b"junction content")
        junction = self.root / "junction"

        def create(path, destination):
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(destination)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, "native junction creation failed")
            self.addCleanup(os.rmdir, path)

        create(junction, target)
        self.assert_equivalent()
        self.assertEqual(environment_manifest(self.root)["junction/file"], ("file", b"junction content"))
        create(target / "cycle", self.root)
        # Do not run the old, unbounded scanner on this unsafe topology.
        with self.assertRaisesRegex(OSError, "cyclic directory traversal"):
            environment_manifest(self.root)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "native FIFO API unavailable")
    def test_fifo_is_ignored_without_reading(self):
        os.mkfifo(self.root / "fifo")
        with patch.object(Path, "read_bytes", side_effect=AssertionError("special file read")):
            self.assert_equivalent()
        self.assertEqual(environment_manifest(self.root), {})

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "native Unix socket API unavailable")
    def test_socket_is_ignored_without_reading(self):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(self.root / "socket"))
            with patch.object(Path, "read_bytes", side_effect=AssertionError("special file read")):
                self.assert_equivalent()
            self.assertEqual(environment_manifest(self.root), {})

    def test_root_stat_errors_propagate(self):
        with patch.object(Path, "stat", side_effect=PermissionError("synthetic root denial")):
            with self.assertRaises(PermissionError):
                environment_manifest(self.root)

    def test_scan_errors_never_return_a_partial_clean_map(self):
        (self.root / "file").write_bytes(b"content")
        child = self.root / "child"
        child.mkdir()
        real_scandir = os.scandir
        for failed in (self.root, child):
            for failure in (PermissionError, FileNotFoundError):
                with self.subTest(directory=failed.name, error=failure.__name__):
                    def scan(directory):
                        if Path(directory) == failed:
                            raise failure("synthetic scan failure")
                        return real_scandir(directory)
                    with patch("os.scandir", scan):
                        with self.assertRaises(failure):
                            environment_manifest(self.root)

    def test_iteration_stat_classification_and_read_errors_propagate(self):
        file = self.root / "file"
        file.write_bytes(b"content")
        with patch.object(Path, "read_bytes", side_effect=PermissionError("synthetic read denial")):
            with self.assertRaises(PermissionError):
                environment_manifest(self.root)
        real_scandir = os.scandir

        class BrokenEntry:
            name = "file"
            path = str(file)

            def stat(self, **options):
                if stage == "stat":
                    raise PermissionError("synthetic stat denial")
                return file.stat()

            def is_dir(self, **options):
                raise PermissionError("synthetic classification denial")

        class BrokenScan:
            def __enter__(self):
                return self

            def __exit__(self, *errors):
                return False

            def __iter__(self):
                if stage == "iteration":
                    with real_scandir(self_root) as entries:
                        yield next(entries)
                    raise PermissionError("synthetic iteration denial")
                yield BrokenEntry()

        self_root = self.root
        for stage in ("iteration", "stat", "classification"):
            with self.subTest(stage=stage), patch("os.scandir", return_value=BrokenScan()):
                with self.assertRaises(PermissionError):
                    environment_manifest(self.root)

    @unittest.skipUnless(os.name == "posix", "native POSIX permissions")
    def test_native_unreadable_directory_is_rejected(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses POSIX mode restrictions; synthetic denial tests still run")
        child = self.root / "private"
        child.mkdir()
        (child / "file").write_bytes(b"content")
        self.addCleanup(child.chmod, 0o700)
        child.chmod(0)
        with self.assertRaises(PermissionError):
            environment_manifest(self.root)

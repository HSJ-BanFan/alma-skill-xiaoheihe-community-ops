"""POSIX system-vault adapters; never fall back to credential files."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import re
import subprocess
import sys
import time
import uuid

from .exceptions import XhhConfigError

SERVICE = "xiaoheihe-tools.accounts.v1"
FALLBACK = "Use explicit --env, or --config with a user-owned file of permission 0600."
MAX_CHUNKS = 4096


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _unavailable(message):
    return XhhConfigError(message + " " + FALLBACK)


def _scope(root):
    return hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()


class KeychainStore:
    protection = "macos-keychain"
    chunk_size = 2000

    def __init__(self, root):
        self.scope = _scope(root)

    def _run(self, arguments, *, input=None):
        # Never expose secrets through argv, inherited XHH variables or errors.
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("XHH_") and key != "PYTHONPATH"}
        try:
            return subprocess.run(
                ["/usr/bin/security", *arguments], input=input,
                capture_output=True, text=True, encoding="utf-8",
                env=environment, timeout=30, shell=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise _unavailable("macOS Keychain unavailable; unlock the login Keychain in a user session.") from None

    def _get(self, scope):
        result = self._run(["find-generic-password", "-a", scope, "-s", SERVICE, "-w"])
        if result.returncode == 44:  # errSecItemNotFound, distinct from locked/unavailable.
            return None
        if result.returncode:
            raise _unavailable("macOS Keychain locked or unavailable; unlock the login Keychain in a user session.")
        try:
            return base64.b64decode(result.stdout.strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeError):
            raise XhhConfigError("Managed Keychain secret is malformed; it was not reset") from None

    def _put(self, scope, value):
        # Interactive security parses these fixed tokens. Base64 has no quotes,
        # whitespace, shell substitutions or command separators.
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        command = f"add-generic-password -U -a {scope} -s {SERVICE} -w {encoded}\n"
        if len(command) >= 4096:
            raise XhhConfigError("Managed Keychain record exceeds the interactive command limit")
        result = self._run(["-i"], input=command)
        if result.returncode or self._get(scope) != value:
            raise _unavailable("macOS Keychain write failed; unlock the login Keychain and retry.")

    def _manifest(self, value):
        try:
            manifest = json.loads(value, object_pairs_hook=_unique_object)
            if (not isinstance(manifest, dict)
                    or set(manifest) != {"version", "revision", "chunks", "sha256"}
                    or type(manifest["version"]) is not int or manifest["version"] != 1
                    or type(manifest["chunks"]) is not int or not 1 <= manifest["chunks"] <= MAX_CHUNKS
                    or not isinstance(manifest["revision"], str)
                    or not re.fullmatch(r"[0-9a-f]{32}", manifest["revision"])
                    or not isinstance(manifest["sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"])):
                raise ValueError()
            return manifest
        except (ValueError, TypeError, RecursionError):
            raise XhhConfigError("Managed Keychain manifest is malformed; it was not reset") from None

    def _chunk_scope(self, manifest, index):
        return f"{self.scope}-{manifest['revision']}-{index}"

    def read(self):
        value = self._get(self.scope)
        if value is None:
            return None
        manifest = self._manifest(value)
        chunks = []
        for index in range(manifest["chunks"]):
            chunk = self._get(self._chunk_scope(manifest, index))
            if (not chunk or len(chunk) > self.chunk_size
                    or index < manifest["chunks"] - 1 and len(chunk) != self.chunk_size):
                raise XhhConfigError("Managed Keychain chunks are missing or malformed; it was not reset")
            chunks.append(chunk)
        try:
            raw = base64.b64decode("".join(chunks), validate=True)
            if hashlib.sha256(raw).hexdigest() != manifest["sha256"]:
                raise ValueError()
            return raw.decode("utf-8")
        except (ValueError, UnicodeError):
            raise XhhConfigError("Managed Keychain secret is malformed; it was not reset") from None

    def _delete_chunks(self, manifest):
        for index in range(manifest["chunks"]):
            try:
                self._run(["delete-generic-password", "-a",
                           self._chunk_scope(manifest, index), "-s", SERVICE])
            except XhhConfigError:
                pass  # Failed cleanup leaves encrypted entries, never files.

    def write(self, value):
        previous = self._get(self.scope)
        previous = self._manifest(previous) if previous is not None else None
        raw = value.encode("utf-8")
        encoded = base64.b64encode(raw).decode("ascii")
        chunks = [encoded[index:index + self.chunk_size]
                  for index in range(0, len(encoded), self.chunk_size)]
        if not 1 <= len(chunks) <= MAX_CHUNKS:
            raise XhhConfigError("Managed Keychain record exceeds the supported size")
        manifest = {"version": 1, "revision": uuid.uuid4().hex,
                    "chunks": len(chunks), "sha256": hashlib.sha256(raw).hexdigest()}
        try:
            for index, chunk in enumerate(chunks):
                self._put(self._chunk_scope(manifest, index), chunk)
        except XhhConfigError:
            self._delete_chunks(manifest)
            raise
        # Publish the manifest only after every immutable chunk is retained.
        # An uncertain manifest write leaves chunks intact for either outcome.
        self._put(self.scope, json.dumps(manifest))
        if previous is not None:
            self._delete_chunks(previous)


class SecretServiceStore:
    protection = "linux-secretservice"

    def __init__(self, root):
        self.scope = _scope(root)
        requested = os.environ.get("PYTHON_KEYRING_BACKEND")
        if requested and requested != "keyring.backends.SecretService.Keyring":
            raise _unavailable("Unsafe or unsupported keyring backend rejected; select SecretService.")
        if any("KEYRING_PROPERTY_" in key for key in os.environ):
            raise _unavailable("Keyring property overrides are unsupported for managed credentials; remove KEYRING_PROPERTY variables.")
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            raise _unavailable("Linux SecretService needs a user D-Bus session; start an unlocked secret-service daemon in that session (headless sessions need explicit setup).")
        try:
            # Deliberately bypass keyring.get_keyring and all plugin/fallback chains.
            import secretstorage
            from keyring.backends.SecretService import Keyring

            class UnlockedKeyring(Keyring):
                def get_preferred_collection(self):
                    # Resolve the existing default without creating or prompting.
                    connection = secretstorage.dbus_init()
                    try:
                        collection = secretstorage.Collection(
                            connection, "/org/freedesktop/secrets/aliases/default")
                        if collection.is_locked():
                            raise RuntimeError()
                        return collection
                    except Exception:
                        connection.close()
                        raise

                def unlock(self, item):
                    if item.is_locked():
                        raise RuntimeError()

            self.keyring = UnlockedKeyring()
            if self.keyring.priority <= 0:
                raise RuntimeError()
        except ImportError:
            raise _unavailable("Linux managed credentials need optional keyring and SecretStorage; install xiaoheihe-tools[credentials] or pip install keyring.") from None
        except Exception:
            raise _unavailable("Linux SecretService unavailable; start an unlocked secret-service daemon in the current user D-Bus session.") from None

    def read(self):
        try:
            value = self.keyring.get_password(SERVICE, self.scope)
        except Exception:
            raise _unavailable("Linux SecretService locked or unavailable; unlock the collection in the current user session.") from None
        if value is not None and not isinstance(value, str):
            raise XhhConfigError("Managed SecretService secret is malformed; it was not reset")
        return value

    def write(self, value):
        try:
            self.keyring.set_password(SERVICE, self.scope, value)
        except Exception:
            raise _unavailable("Linux SecretService write failed; unlock the collection in the current user session.") from None
        if self.read() != value:
            raise _unavailable("Linux SecretService did not retain the credential; check the unlocked collection.")


def store_backend(root):
    if sys.platform == "win32":
        return None  # Built-in ctypes DPAPI remains in accounts.py.
    if sys.platform == "darwin":
        return KeychainStore(root)
    if sys.platform.startswith("linux"):
        return SecretServiceStore(root)
    raise _unavailable("Managed credentials are unsupported on this operating system.")


@contextmanager
def posix_lock(root):
    import fcntl

    # Avoid aliases through symlinks and reject insecure existing private roots.
    if root.is_symlink():
        raise XhhConfigError("Account store cannot use symbolic links")
    if (root / "accounts.json").exists():
        raise _unavailable("A file-based account store exists here; select its original operating system or a separate data directory.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise XhhConfigError("Account directory must be user-owned with permission 0700")
    descriptor = os.open(root / "accounts.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    acquired = False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise XhhConfigError("Account lock must be a private user-owned regular file")
        deadline = time.monotonic() + 30
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise XhhConfigError("Account store is busy")
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)

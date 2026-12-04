"""Explicit account selection with current-user system credential storage."""
from __future__ import annotations

import base64
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

from .config import XhhConfig
from .credential_store import store_backend as _store_backend, posix_lock
from .web_context import WebSessionContext
from .exceptions import (
    XhhConfigError,
    XhhIdentityUnboundError,
    XhhSessionMissingError,
)

_CONFIG_KEYS = {"timeout", "protocol_mode"}
_LEGACY_CONFIG_KEYS = {"java", "imei", "device_info", "app_version", "os_version", "user_agent_app"}
_PROTOCOLS = frozenset({"web"})
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10))}
_LOGIN_PROTOCOLS = {"creator": "web", "qr": "web", "browser": "web", "web-qr": "web"}


def _observation_time() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True, repr=False, slots=True)
class VerifiedLoginObservation:
    """Candidate login successfully checked against the online account UID."""

    identity: str
    protocol: str
    method: str
    verified_at: str = field(default_factory=_observation_time)




@dataclass
class ManagedAccount:
    alias: str
    identity: str
    config: dict
    revision: str
    sessions: dict[str, str] = field(default_factory=dict, repr=False)
    risk_token: str | None = field(default=None, repr=False)
    verified_identity: VerifiedLoginObservation | None = field(default=None, repr=False)
    session_contexts: dict[str, WebSessionContext] = field(default_factory=dict, repr=False)


    def select_session(self, protocol: str | None = None) -> "SessionSelection":
        if protocol not in (None, "web"):
            raise XhhConfigError("protocol must be web")
        if "web" not in self.sessions:
            error = _missing_session(self, "web")
            if protocol is None:
                error.code = "session_missing"
            raise error
        return SessionSelection("web", protocol is not None, "web", False)


@dataclass(frozen=True)
class SessionSelection:
    protocol: str
    explicit: bool
    preferred: str | None
    fallback: bool

    def public(self) -> dict:
        return {
            "protocol": self.protocol,
            "explicit": self.explicit,
            "preferred": self.preferred,
            "fallback": self.fallback,
        }



def _missing_session(account, protocol):
    return XhhSessionMissingError("Account has no stored Web session", code="web_session_missing",
        fix=f"run account login {account.alias} --method creator --confirm; use the same data directory")


class _Blob(C.Structure):
    _fields_ = [("size", W.DWORD), ("data", C.POINTER(C.c_ubyte))]


def _function(dll, name, args, result):
    function = getattr(dll, name)
    function.argtypes, function.restype = args, result
    return function


def _windows():
    if sys.platform != "win32":
        raise XhhConfigError("Managed accounts require Windows DPAPI; no plaintext fallback")
    return C.WinDLL("kernel32", use_last_error=True)


def _free(pointer):
    _function(_windows(), "LocalFree", [W.HLOCAL], W.HLOCAL)(C.cast(pointer, W.HLOCAL))


def _dpapi(data: bytes, *, decrypt=False) -> bytes:
    _windows()
    dll = C.WinDLL("crypt32", use_last_error=True)
    name = "CryptUnprotectData" if decrypt else "CryptProtectData"
    description_type = C.POINTER(W.LPWSTR) if decrypt else W.LPCWSTR
    function = _function(dll, name, [C.POINTER(_Blob), description_type, C.POINTER(_Blob),
        C.c_void_p, C.c_void_p, W.DWORD, C.POINTER(_Blob)], W.BOOL)
    buffer = C.create_string_buffer(data)
    source = _Blob(len(data), C.cast(buffer, C.POINTER(C.c_ubyte)))
    target = _Blob()
    if not function(C.byref(source), None, None, None, None, 1, C.byref(target)):
        raise XhhConfigError("Credential protection failed")
    try:
        return C.string_at(target.data, target.size)
    finally:
        _free(target.data)


def _restrict_directory(path: Path):
    # Protected owner-rights DACL is inherited by all newly created store files.
    dll = C.WinDLL("advapi32", use_last_error=True)
    convert = _function(dll, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
        [W.LPCWSTR, W.DWORD, C.POINTER(C.c_void_p), C.POINTER(W.DWORD)], W.BOOL)
    set_security = _function(dll, "SetFileSecurityW", [W.LPCWSTR, W.DWORD, C.c_void_p], W.BOOL)
    descriptor = C.c_void_p()
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, C.byref(descriptor), None):
        raise XhhConfigError("Private directory protection failed")
    try:
        if not set_security(str(path), 0x80000004, descriptor):
            raise XhhConfigError("Private directory protection failed")
    finally:
        _free(descriptor)


def _alias(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value) or value.upper() in _RESERVED:
        raise XhhConfigError("Invalid account alias")
    return value.casefold()


def _identity(value, *, optional=False):
    if optional and value in (None, ""):
        return ""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,32}", value):
        raise XhhIdentityUnboundError("Account identity must be numeric")
    return value


def _cookie(value):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 33 or ord(c) > 126 or c == ";" for c in value):
        raise XhhConfigError("Invalid account session cookie")



def _sessions(value):
    if not isinstance(value, dict) or value.keys() - {"app", "web"}:
        raise XhhConfigError("Invalid account sessions")
    cookie = value.get("web")
    if cookie is None:
        return {}
    _cookie(cookie)
    return {"web": cookie}



def _config(values, *, legacy=False):
    if not isinstance(values, dict):
        raise XhhConfigError("Unsupported account configuration")
    if legacy:
        values = {k: v for k, v in values.items() if k not in _LEGACY_CONFIG_KEYS and not k.startswith("signer_")}
        if values.get("protocol_mode") == "app":
            values["protocol_mode"] = "web"
    if values.keys() - _CONFIG_KEYS:
        raise XhhConfigError("Unsupported account configuration")
    for key, value in values.items():
        valid = value == "web" if key == "protocol_mode" else (
            type(value) in (float, int) and 0 < value <= 120 and math.isfinite(value))
        if not valid:
            raise XhhConfigError("Invalid account configuration value")
    return dict(values)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _verified_time(value):
    if (not isinstance(value, str)
            or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00",
                value)):
        raise XhhConfigError("Invalid verified login evidence")
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise XhhConfigError("Invalid verified login evidence") from None
    return value


def _verified_identity(value, identity):
    if (not isinstance(value, dict)
            or set(value) != {"identity", "protocol", "method", "verified_at"}
            or value["identity"] != identity
            or not isinstance(value["method"], str)
            or value["method"] not in _LOGIN_PROTOCOLS
            or _LOGIN_PROTOCOLS[value["method"]] != value["protocol"]):
        raise XhhConfigError("Invalid verified login evidence")
    _identity(value["identity"])
    return VerifiedLoginObservation(
        **{**value, "verified_at": _verified_time(value["verified_at"])})






def _public(account, **extra):
    identity = account.identity
    masked = identity[:2] + "*" * (len(identity) - 4) + identity[-2:] if len(identity) > 4 else "*" * len(identity)
    sessions = {protocol: {"present": protocol in account.sessions,
                           "state": "stored" if protocol in account.sessions else "missing"}
                for protocol in ("web",)}
    return {"alias": account.alias, "identity_masked": masked,
            "authenticated": bool(account.sessions),
            "state": "logged_in" if account.sessions else "needs_login",
            "sessions": sessions,
            "storage": "windows-dpapi", "protocol_mode": "web",
            **extra}


class AccountStore:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        if sys.platform != "win32":
            if self.root.is_symlink():
                raise XhhConfigError("Account store cannot use symbolic links")
            self.root = self.root.resolve()
        self.backend = _store_backend(self.root)

    def _public(self, account, **extra):
        return _public(account, storage=(self.backend.protection if self.backend
                                        else "windows-dpapi"), **extra)

    @contextmanager
    def _locked(self):
        if self.backend is not None:
            try:
                with posix_lock(self.root):
                    yield
            except OSError:
                raise XhhConfigError("Account store lock unavailable") from None
            return
        kernel = _windows()
        create = _function(kernel, "CreateMutexW", [C.c_void_p, W.BOOL, W.LPCWSTR], W.HANDLE)
        wait = _function(kernel, "WaitForSingleObject", [W.HANDLE, W.DWORD], W.DWORD)
        release = _function(kernel, "ReleaseMutex", [W.HANDLE], W.BOOL)
        close = _function(kernel, "CloseHandle", [W.HANDLE], W.BOOL)
        digest = hashlib.sha256(str(self.root.resolve()).casefold().encode()).hexdigest()
        handle = create(None, False, "Global\\xhh-sdk-accounts-" + digest)
        if not handle:
            raise XhhConfigError("Account store lock unavailable")
        acquired = False
        try:
            acquired = wait(handle, 30000) in (0, 0x80)
            if not acquired:
                raise XhhConfigError("Account store is busy")
            for path in (self.root, self.root / "accounts.json"):
                if path.exists() and path.lstat().st_file_attributes & 0x400:
                    raise XhhConfigError("Account store cannot use reparse points")
            yield
        except XhhConfigError:
            raise
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            raise XhhConfigError("Account store operation failed") from None
        finally:
            if acquired:
                release(handle)
            close(handle)

    def _read(self):
        path = self.root / "accounts.json"
        if self.backend is not None:
            raw_document = self.backend.read()
            if raw_document is None:
                return {}
        else:
            if not path.exists():
                return {}
            raw_document = None
        try:
            document = json.loads(raw_document if self.backend is not None
                                  else path.read_bytes(), object_pairs_hook=_object)
            if (not isinstance(document, dict)
                    or set(document) != {"schema_version", "accounts"}
                    or type(document["schema_version"]) is not int
                    or document["schema_version"] not in (1, 2, 3, 4)
                    or not isinstance(document["accounts"], dict)):
                raise ValueError()
            accounts = {}
            for key, sealed in document["accounts"].items():
                protection = self.backend.protection if self.backend else "windows-dpapi"
                if not isinstance(sealed, dict) or set(sealed) != {"protection", "value"} or sealed.get("protection") != protection:
                    raise ValueError()
                if self.backend is None:
                    raw = _dpapi(base64.b64decode(sealed["value"], validate=True), decrypt=True)
                    value = json.loads(raw, object_pairs_hook=_object)
                else:
                    value = sealed["value"]
                if not isinstance(value, dict):
                    raise ValueError()
                required = {"alias", "identity", "config", "revision"}
                if not required <= set(value):
                    raise ValueError()
                if "sessions" in value:
                    sessions = _sessions(value["sessions"])
                elif "pkey" in value:
                    mode = (value.get("config") or {}).get("protocol_mode", "app")
                    sessions = _sessions({mode: value["pkey"]}) if value["pkey"] is not None else {}
                else:
                    raise ValueError()
                account = ManagedAccount(
                    alias=value["alias"], identity=value["identity"],
                    config=_config(value["config"], legacy=True), revision=value["revision"],
                    sessions=sessions, risk_token=value.get("risk_token"),
                )
                if key != _alias(account.alias) or not isinstance(account.identity, str) or not re.fullmatch(r"[0-9a-f]{32}", account.revision):
                    raise ValueError()
                _identity(account.identity, optional=not account.sessions)
                _config(account.config)
                contexts = value.get("session_contexts", {})
                if not isinstance(contexts, dict) or contexts.keys() - {"app", "web"}:
                    raise ValueError()
                if "web" in contexts:
                    if "web" not in sessions:
                        raise ValueError()
                    account.session_contexts["web"] = WebSessionContext.from_dict(contexts["web"])
                    account.risk_token = account.session_contexts["web"].risk_token
                elif (value.get("config") or {}).get("protocol_mode") == "app":
                    account.risk_token = None
                observation = value.get("verified_identity")
                if observation is not None and not (
                        isinstance(observation, dict) and observation.get("protocol") == "app"):
                    account.verified_identity = _verified_identity(observation, account.identity)
                allowed = {"alias", "identity", "config", "revision", "sessions", "pkey", "risk_token",
                           "verified_identity", "login_phone", "login_phones", "phone", "session_contexts"}
                if document["schema_version"] in (3, 4) and any(
                        k not in allowed and k not in _LEGACY_CONFIG_KEYS and not k.startswith("signer_") for k in value):
                    raise ValueError()
                accounts[key] = account
            return accounts
        except XhhIdentityUnboundError:
            raise
        except (XhhConfigError, OSError, ValueError, TypeError, KeyError, RecursionError):
            raise XhhConfigError("Account store is corrupt or unreadable; it was not reset") from None

    def _write(self, accounts):
        def payload(item):
            value = {"alias": item.alias, "identity": item.identity,
                     "sessions": item.sessions, "config": item.config,
                     "revision": item.revision, "risk_token": item.risk_token}
            if item.session_contexts:
                value["session_contexts"] = {name: context.to_dict()
                                             for name, context in item.session_contexts.items()}
            if item.verified_identity is not None:
                observation = item.verified_identity
                value["verified_identity"] = {
                    "identity": observation.identity, "protocol": observation.protocol,
                    "method": observation.method, "verified_at": observation.verified_at}
                value["login_phones"] = []  # Empty wire field keeps schema 3/4 readable by older Web consumers.
            return value

        version = 3 if any(item.verified_identity is not None
                           for item in accounts.values()) else 2
        if any(item.session_contexts for item in accounts.values()):
            version = 4
        document = {"schema_version": version, "accounts": {key: {
            "protection": self.backend.protection if self.backend else "windows-dpapi",
            "value": (payload(item) if self.backend else
                      base64.b64encode(_dpapi(json.dumps(payload(item)).encode())).decode())}
            for key, item in accounts.items()}}
        if self.backend is not None:
            self.backend.write(json.dumps(document, ensure_ascii=True))
            return
        self.root.mkdir(parents=True, exist_ok=True)
        _restrict_directory(self.root)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, delete=False) as stream:
                name = stream.name
                json.dump(document, stream, ensure_ascii=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.root / "accounts.json")
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    def _find(self, accounts, key):
        if key not in accounts:
            raise XhhConfigError("Account not found")
        return accounts[key]

    def add(self, alias: str, *, identity: str | None = None) -> dict:
        key, identity = _alias(alias), _identity(identity, optional=True)
        with self._locked():
            accounts = self._read()
            if key in accounts:
                raise XhhConfigError("Account alias already exists")
            account = ManagedAccount(alias=alias, identity=identity, config={},
                                     revision=uuid.uuid4().hex)
            accounts[key] = account
            self._write(accounts)
            return self._public(account, changed=True)


    def list(self) -> list[dict]:
        with self._locked():
            return [self._public(a) for _, a in sorted(self._read().items())]



    def status(self, alias: str, *, expected_revision: str | None = None,
               verified_identity: str | None = None) -> dict:
        with self._locked():
            account = self._find(self._read(), _alias(alias))
            if expected_revision is not None and account.revision != expected_revision:
                raise XhhConfigError("Account changed during status; retry", code="account_changed")
            if verified_identity is not None and (expected_revision is None or _identity(verified_identity) != account.identity):
                raise XhhConfigError("Invalid status identity verification")
            return self._public(account, session_valid="not_checked", api_identity_verified=False,
                                risk_token_present=bool(account.risk_token))

    def get(self, alias: str) -> ManagedAccount:
        key = _alias(alias)
        with self._locked():
            return self._find(self._read(), key)

    def _change(self, alias, change):
        key = _alias(alias)
        with self._locked():
            accounts = self._read()
            account = self._find(accounts, key)
            change(account)
            account.revision = uuid.uuid4().hex
            self._write(accounts)
            return self._public(account, changed=True)

    def configure(self, alias: str, values: dict) -> dict:
        values = _config(values)
        return self._change(alias, lambda account: account.config.update(values))


    def save_login(self, alias: str, *, pkey: str, identity: str, expected_revision: str,
                   protocol_mode: str = "web", observation: VerifiedLoginObservation | None = None,
                   web_context: WebSessionContext | None = None) -> dict:
        _cookie(pkey)
        identity = _identity(identity)
        if protocol_mode != "web" or web_context is not None and not isinstance(web_context, WebSessionContext):
            raise XhhConfigError("Web session and validated context required")
        attestation = None
        if observation is not None:
            if not isinstance(observation, VerifiedLoginObservation):
                raise XhhConfigError("Invalid verified login evidence")
            if observation.method == "web-qr" and web_context is None:
                raise XhhConfigError("Web QR login requires a restorable Web context")
            attestation = _verified_identity({"identity": observation.identity, "protocol": observation.protocol,
                "method": observation.method, "verified_at": observation.verified_at}, identity)
        def update(account):
            if account.revision != expected_revision:
                raise XhhConfigError("Account changed during login; start login again")
            if account.identity and account.identity != identity:
                raise XhhConfigError("Login identity does not match the bound account")
            account.identity = identity
            account.sessions = {"web": pkey}
            account.session_contexts = {"web": web_context} if web_context else {}
            if web_context is not None:
                account.risk_token = web_context.risk_token
            if attestation is not None:
                account.verified_identity = attestation
        return self._change(alias, update)

    def logout(self, alias: str, *, protocol: str | None = None) -> dict:
        def update(account):
            selected = account.select_session(protocol).protocol
            account.sessions.pop(selected, None)
            account.session_contexts.pop(selected, None)
        return self._change(alias, update)

    def logout_all(self, alias: str) -> dict:
        def update(account):
            account.sessions.clear()
            account.session_contexts.clear()
        return self._change(alias, update)


    def set_risk_token(self, alias: str, token: str) -> dict:
        _cookie(token)
        def update(account):
            account.risk_token = token
            if "web" in account.session_contexts:
                account.session_contexts["web"] = replace(account.session_contexts["web"], risk_token=token)
        return self._change(alias, update)

    def remove(self, alias: str) -> dict:
        key = _alias(alias)
        with self._locked():
            accounts = self._read()
            account = self._find(accounts, key)
            del accounts[key]
            self._write(accounts)
            return {"alias": account.alias, "changed": True, "removed": True}

    def get_config(self, alias: str, *, protocol: str | None = None) -> XhhConfig:
        account = self.get(alias)
        selection = account.select_session(protocol)
        selected = selection.protocol
        pkey = account.sessions[selected]
        if not pkey:
            raise _missing_session(account, selected)
        _identity(account.identity)
        try:
            web_context = account.session_contexts.get("web") if selected == "web" else None
            config = XhhConfig(pkey=pkey, heybox_id=account.identity,
                               risk_token=web_context.risk_token if web_context else account.risk_token,
                               web_context=web_context,
                               **{**account.config, "protocol_mode": selected},
                               extra={"session_revision": account.revision})
            config.validate()
            return config
        except XhhIdentityUnboundError:
            raise
        except (XhhConfigError, TypeError, ValueError):
            raise XhhConfigError("Invalid managed account configuration") from None

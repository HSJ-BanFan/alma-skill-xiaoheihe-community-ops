"""Validated Web device inputs and the deliberately small restorable context."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import stat

from .exceptions import XhhConfigError


def _invalid() -> XhhConfigError:
    return XhhConfigError(
        "A private Web context with legitimate device_id and web_version is required; "
        "fresh headless device initialization is UNVERIFIED",
        code="web_context_required")


def cookie_value(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and all(33 <= ord(c) <= 126 and c != ";" for c in value))


def numeric_uid(value: object) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value)
        if re.fullmatch(r"[0-9]{1,32}", text):
            return text
    return None


def web_os_type(user_agent: str) -> str:
    """Fixed official Ar() classification, including its Mac fallback."""
    if re.search(r"harmony|arkweb", user_agent, re.I):
        return "ohos"
    if re.search(r"android", user_agent, re.I):
        return "Android"
    if re.search(r"\b(iPad|iPhone|iPod)\b", user_agent) and "Windows" not in user_agent:
        return "iOS"
    if re.search(r"Macintosh|Mac OS X", user_agent):
        return "Mac"
    return "Windows" if "Windows NT" in user_agent else "Mac"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def private_json(path: str | Path) -> dict:
    """Read bounded private input without following POSIX links or special files."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        if os.name == "posix":
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_size > 65536
                    or os.name == "posix" and (
                        info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)):
                raise _invalid()
            data = stream.read(65537)
        if len(data) > 65536:
            raise _invalid()
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(value, dict):
            raise _invalid()
        return value
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise _invalid() from None


@dataclass(frozen=True, slots=True)
class WebPublicParams:
    device_id: str = field(repr=False)
    web_version: str
    x_os_type: str = "Windows"
    user_agent: str = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    origin: str = "https://www.xiaoheihe.cn"

    def __post_init__(self):
        if (not isinstance(self.device_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", self.device_id)
                or not isinstance(self.web_version, str)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", self.web_version)
                or not isinstance(self.user_agent, str) or not 1 <= len(self.user_agent) <= 1024
                or any(ord(c) < 32 or ord(c) > 126 for c in self.user_agent)
                or self.x_os_type != web_os_type(self.user_agent)
                or self.origin not in {"https://www.xiaoheihe.cn", "https://creator.xiaoheihe.cn"}):
            raise _invalid()

    def query(self, identity: str = "", *, app: str = "heybox") -> dict:
        return {"app": app, "heybox_id": identity, "os_type": "web",
                "x_app": "heybox_website", "x_client_type": "weboutapp",
                "x_os_type": self.x_os_type, "web_version": self.web_version,
                "device_id": self.device_id}

    def to_dict(self) -> dict:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class WebSessionContext:
    public: WebPublicParams
    risk_token: str | None = field(default=None, repr=False)
    schema_version: int = 1

    def __post_init__(self):
        if (not isinstance(self.public, WebPublicParams) or type(self.schema_version) is not int
                or self.schema_version != 1
                or self.risk_token is not None and not cookie_value(self.risk_token)):
            raise _invalid()

    def to_dict(self) -> dict:
        # No arbitrary cookies. Authentication cookies derive from sessions.web and UID.
        return {"schema_version": 1, "public": self.public.to_dict(),
                "risk_token": self.risk_token}

    @classmethod
    def from_dict(cls, value: dict) -> "WebSessionContext":
        try:
            if not isinstance(value, dict) or set(value) != {"schema_version", "public", "risk_token"}:
                raise _invalid()
            return cls(public=WebPublicParams(**value["public"]),
                       risk_token=value["risk_token"], schema_version=value["schema_version"])
        except (TypeError, KeyError):
            raise _invalid() from None

    @classmethod
    def from_file(cls, path: str | Path) -> "WebSessionContext":
        return cls.from_dict(private_json(path))


@dataclass(frozen=True, slots=True)
class WebAuthContext:
    session: WebSessionContext
    request_timeout: float = 30.0

    def __post_init__(self):
        if (not isinstance(self.session, WebSessionContext)
                or type(self.request_timeout) not in (int, float)
                or not math.isfinite(self.request_timeout) or not 0 < self.request_timeout <= 120):
            raise _invalid()

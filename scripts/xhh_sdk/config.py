"""Client configuration: credentials + device binding + endpoints.

Credentials can come from the environment (XHH_PKEY / XHH_HEYBOX_ID /
XHH_RISK_TOKEN) or from a JSON config file. The file stores the
session cookie value (`pkey`), which is a credential: keep it out of git.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .exceptions import XhhConfigError
from .web_context import WebSessionContext

DEFAULT_API_BASE = "https://api.xiaoheihe.cn"
DEFAULT_WEB_ORIGIN = "https://www.xiaoheihe.cn"


@dataclass
class XhhConfig:
    """Everything the client needs to sign and send requests."""

    pkey: str = field(repr=False)
    heybox_id: str
    api_base: str = DEFAULT_API_BASE
    web_origin: str = DEFAULT_WEB_ORIGIN
    timeout: float = 30.0
    user_agent_web: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    extra: dict = field(default_factory=dict)
    protocol_mode: str = "web"
    risk_token: str | None = field(default=None, repr=False)
    web_context: WebSessionContext | None = field(default=None, repr=False)

    def validate(self) -> None:
        if self.web_context is not None and not isinstance(self.web_context, WebSessionContext):
            raise XhhConfigError("web_context must be a validated WebSessionContext")
        if self.protocol_mode != "web":
            raise XhhConfigError("protocol_mode must be web")
        for name, value in (("pkey", self.pkey), ("heybox_id", self.heybox_id)):
            if not isinstance(value, str) or not value.strip():
                raise XhhConfigError(f"{name} is required and must be a non-empty string")
            if any(c in value for c in "\r\n\x00;"):
                raise XhhConfigError(f"{name} contains an illegal character")
        if not str(self.heybox_id).isdigit():
            raise XhhConfigError("heybox_id must be numeric")
        if self.risk_token is not None and (
                not isinstance(self.risk_token, str) or not self.risk_token
                or any(ord(c) < 33 or ord(c) > 126 or c == ";" for c in self.risk_token)):
            raise XhhConfigError("risk_token must be a nonempty ASCII cookie value")
        if not self.api_base.startswith("https://"):
            raise XhhConfigError("api_base must be an https:// URL")
        if not 0 < float(self.timeout) <= 120:
            raise XhhConfigError("timeout must be within (0, 120]")



    @property
    def cookie_web(self) -> str:
        if self.web_context is not None:
            cookie = (f"pkey={self.pkey}; user_pkey={self.pkey}; "
                      f"heybox_id={self.heybox_id}; user_heybox_id={self.heybox_id};")
            risk = self.web_context.risk_token
        else:
            cookie = f"user_pkey={self.pkey}; user_heybox_id={self.heybox_id};"
            risk = self.risk_token
        return cookie + (f" x_xhh_tokenid={risk};" if risk else "")


    @classmethod
    def from_env(cls) -> "XhhConfig":
        config = cls(pkey=os.environ.get("XHH_PKEY", ""), heybox_id=os.environ.get("XHH_HEYBOX_ID", ""),
                     api_base=os.environ.get("XHH_API_BASE", DEFAULT_API_BASE),
                     protocol_mode=os.environ.get("XHH_PROTOCOL_MODE", "web"),
                     risk_token=os.environ.get("XHH_RISK_TOKEN") or None)
        config.validate()
        return config

    @classmethod
    def from_file(cls, path: str | Path) -> "XhhConfig":
        """Build from a JSON file containing user-supplied credentials."""
        file = Path(path)
        try:
            if os.name == "posix":
                descriptor = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, encoding="utf-8-sig") as stream:
                    info = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                            or stat.S_IMODE(info.st_mode) != 0o600):
                        raise XhhConfigError("explicit --config requires a user-owned regular file with permission 0600")
                    raw = json.load(stream)
            else:
                raw = json.loads(file.read_text(encoding="utf-8-sig"))
        except OSError:
            raise XhhConfigError("config file unreadable; use a private regular file") from None
        except (ValueError, RecursionError):
            raise XhhConfigError("config file is not valid JSON") from None
        if not isinstance(raw, dict):
            raise XhhConfigError("config file must contain a JSON object")
        known = {k: v for k, v in raw.items()
                 if k in cls.__dataclass_fields__ and k != "extra"}
        unknown = {k: v for k, v in raw.items() if k not in cls.__dataclass_fields__
                   and k not in {"java", "imei", "device_info", "app_version", "os_version", "user_agent_app"}
                   and not k.startswith("signer_")}
        try:
            if known.get("web_context") is not None:
                known["web_context"] = WebSessionContext.from_dict(known["web_context"])
            config = cls(**known)
            config.extra.update(unknown)
            config.validate()
        except (TypeError, ValueError, AttributeError):
            raise XhhConfigError("invalid configuration; required fields or types are incorrect") from None
        return config

    def save(self, path: str | Path) -> Path:
        """Persist to a JSON file (chmod 600 on POSIX)."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "pkey": self.pkey,
            "heybox_id": self.heybox_id,
            "api_base": self.api_base,
            "protocol_mode": self.protocol_mode,
        }
        if self.risk_token is not None:
            data["risk_token"] = self.risk_token
        if self.web_context is not None:
            data["web_context"] = self.web_context.to_dict()
        if os.name == "posix":
            name = None
            try:
                if target.is_symlink():
                    raise OSError()
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                                 delete=False) as stream:
                    name = stream.name
                    json.dump(data, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, target)
            except OSError:
                raise XhhConfigError("explicit --config could not be saved privately with permission 0600") from None
            finally:
                if name and os.path.exists(name):
                    os.unlink(name)
            return target
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

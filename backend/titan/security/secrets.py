"""Secret storage backed by the OS credential store.

On Windows, `keyring` uses Windows Credential Manager. Secrets are never
logged, never returned in reprs, and never passed to model prompts: the
agent layer only ever receives `SecretStore.has()` booleans.
"""
from __future__ import annotations

from typing import Protocol

SERVICE = "titan-ai"


class _Backend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...


class SecretStore:
    def __init__(self, backend: _Backend | None = None):
        if backend is None:
            import keyring  # imported lazily so tests run without it
            backend = keyring
        self._b = backend

    def has(self, name: str) -> bool:
        return self._b.get_password(SERVICE, name) is not None

    def get(self, name: str) -> str:
        v = self._b.get_password(SERVICE, name)
        if v is None:
            raise KeyError(f"secret '{name}' is not set")
        return v

    def set(self, name: str, value: str) -> None:
        self._b.set_password(SERVICE, name, value)

    def __repr__(self) -> str:
        return "SecretStore(<redacted>)"


class EnvBackend:
    """Read-only secrets from environment variables, for cloud hosts whose secret
    manager injects env vars (Render/Fly/Koyeb/Docker). Name `owner_token` is read
    from TITAN_SECRET_OWNER_TOKEN. Writing is refused: rotate secrets in the host's
    dashboard, never from inside the app."""

    PREFIX = "TITAN_SECRET_"

    def __init__(self, environ=None):
        import os
        self._env = os.environ if environ is None else environ

    def get_password(self, service: str, username: str) -> str | None:
        v = self._env.get(self.PREFIX + username.upper())
        return v or None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise RuntimeError("cloud secrets are read-only; set them in the hosting provider's secret settings")


def redact(text: str, secrets: list[str]) -> str:
    """Remove any known secret values from text before logging."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


class RedactingFilter:
    """logging.Filter that scrubs registered secret values and common
    credential patterns from every record before it is emitted."""

    import re as _re
    _PATTERNS = [_re.compile(r"(?i)(signature|api[_-]?key|x-mbx-apikey|token|secret|password)=([^&\s]+)"),
                 _re.compile(r"(?i)(x-api-key|authorization|x-mbx-apikey)(['\"]?\s*[:=]\s*['\"]?)([^'\"\s,}]+)")]

    def __init__(self, secret_values: list[str] | None = None):
        self._values = [v for v in (secret_values or []) if v]

    def add(self, value: str) -> None:
        if value:
            self._values.append(value)

    def scrub(self, text: str) -> str:
        text = redact(text, self._values)
        text = self._PATTERNS[0].sub(lambda m: f"{m.group(1)}=***", text)
        text = self._PATTERNS[1].sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
        return text

    def filter(self, record) -> bool:
        record.msg = self.scrub(record.getMessage())
        record.args = ()
        return True

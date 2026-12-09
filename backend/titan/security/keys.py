"""Load Binance testnet keys: git-ignored backend/.env first, then the OS credential store.
Values are never printed or logged."""
from __future__ import annotations

import subprocess
from pathlib import Path

KEY_NAME, SECRET_NAME = "binance_testnet_api_key", "binance_testnet_api_secret"
ENV_KEY, ENV_SECRET = "BINANCE_TESTNET_API_KEY", "BINANCE_TESTNET_API_SECRET"


class KeysUnavailable(RuntimeError):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser (no extra dependency). Ignores comments and blanks."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def env_file_is_git_tracked(path: Path) -> bool:
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=path.parent,
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def load_testnet_keys(backend_dir: Path, interactive: bool = False) -> tuple[str, str, str]:
    """Return (key, secret, where). Raises KeysUnavailable if none are configured
    and interactive is False."""
    env_path = backend_dir / ".env"
    env = read_env_file(env_path)
    key, secret = env.get(ENV_KEY, ""), env.get(ENV_SECRET, "")
    if key and secret:
        if env_file_is_git_tracked(env_path):
            raise KeysUnavailable("backend/.env is tracked by git; remove it from git before using it for keys")
        return key, secret, f"{env_path} (key {len(key)} chars, secret {len(secret)} chars; values not shown)"
    from titan.security.secrets import SecretStore
    ss = SecretStore()
    if not (ss.has(KEY_NAME) and ss.has(SECRET_NAME)):
        if not interactive:
            raise KeysUnavailable("no testnet keys in backend/.env or the OS credential store")
        import getpass
        print("No keys in backend/.env or the credential store. Create them at https://testnet.binance.vision")
        ss.set(KEY_NAME, getpass.getpass("Testnet API key (hidden): ").strip())
        ss.set(SECRET_NAME, getpass.getpass("Testnet secret key (hidden): ").strip())
    return ss.get(KEY_NAME), ss.get(SECRET_NAME), "the OS credential store (values not shown)"

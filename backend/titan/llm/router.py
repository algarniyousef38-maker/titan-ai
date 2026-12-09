"""Model routing with budgets.

Tier order: algorithm (free, default) -> local Ollama (free, on this PC) ->
Claude (paid; OFF until the owner enables it and stores a key).
LLMs never sit inside the trust boundary: they may write summaries, never
orders, limits or permissions.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone

from titan.store.db import Store, iso

OLLAMA = "http://127.0.0.1:11434"


class ModelRouter:
    def __init__(self, store: Store, daily_local_tokens: int = 200_000, daily_claude_tokens: int = 0,
                 ollama_url: str = OLLAMA):
        self.store = store
        self.daily_local = daily_local_tokens
        self.daily_claude = daily_claude_tokens     # 0 = Claude disabled (paid service, needs approval)
        self.url = ollama_url
        self._models: list[str] | None = None
        self.last_probe: str | None = None

    # ----------------------------------------------------------- discovery
    def local_models(self, refresh: bool = False) -> list[str]:
        if self._models is not None and not refresh:
            return self._models
        try:
            with urllib.request.urlopen(self.url + "/api/tags", timeout=2) as r:  # noqa: S310 (localhost)
                self._models = [m["name"] for m in json.loads(r.read()).get("models", [])]
            self.last_probe = "ok"
        except Exception as e:  # noqa: BLE001
            self._models = []
            self.last_probe = f"ollama unreachable: {type(e).__name__}"
        return self._models

    def used_today(self, tier: str) -> int:
        day = datetime.now(timezone.utc).date().isoformat()
        return self.store.one("SELECT COALESCE(SUM(tokens_in+tokens_out),0) FROM token_usage WHERE tier=? AND ts>=?",
                              (tier, day)) or 0

    def status(self) -> dict:
        models = self.local_models()
        return {
            "algorithm": {"enabled": True, "cost": 0},
            "local": {"enabled": bool(models), "models": models, "probe": self.last_probe,
                      "used_today": self.used_today("local"), "daily_budget": self.daily_local},
            "claude": {"enabled": self.daily_claude > 0, "used_today": self.used_today("claude"),
                       "daily_budget": self.daily_claude,
                       "note": "off: paid service, needs owner approval and an API key"},
        }

    # ------------------------------------------------------------- calling
    def summarize(self, purpose: str, text: str, max_tokens: int = 200) -> dict:
        """Ask the local model for a short summary; fall back to no-LLM."""
        models = self.local_models()
        if not models:
            return {"tier": "algorithm", "text": None, "reason": self.last_probe or "no local model"}
        if self.used_today("local") >= self.daily_local:
            return {"tier": "algorithm", "text": None, "reason": "local token budget reached"}
        model = next((m for m in models if any(k in m for k in ("qwen", "llama", "mistral", "gemma", "phi"))), models[0])
        body = json.dumps({"model": model, "prompt": text, "stream": False,
                           "options": {"num_predict": max_tokens, "temperature": 0.2}}).encode()
        req = urllib.request.Request(self.url + "/api/generate", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (localhost)
                d = json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            return {"tier": "algorithm", "text": None, "reason": f"ollama error {type(e).__name__}"}
        tin, tout = int(d.get("prompt_eval_count", 0)), int(d.get("eval_count", 0))
        self.store.exec("INSERT INTO token_usage(ts,tier,model,tokens_in,tokens_out,purpose) VALUES(?,?,?,?,?,?)",
                        (iso(), "local", model, tin, tout, purpose))
        return {"tier": "local", "model": model, "text": d.get("response", "").strip(), "tokens": tin + tout}

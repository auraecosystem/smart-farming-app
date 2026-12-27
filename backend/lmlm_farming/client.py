"""Optional local LMLM/Ollama-compatible chat adapter.

The adapter only contacts the configured local inference endpoint when a caller
explicitly requests an advisory. It never sends farm data to a hosted provider.
"""
from __future__ import annotations

import json
import os
from urllib.error import URLError
from urllib.request import Request, urlopen


class LMLMClient:
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.base_url = (base_url or os.getenv(
            "LMLM_BASE_URL", "http://127.0.0.1:11434"
        )).rstrip("/")
        self.model = model or os.getenv("LMLM_MODEL", "lmlm")
        self.timeout_seconds = timeout_seconds

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model and self.timeout_seconds > 0)

    def agricultural_advisory(self, conditions: dict, recommendations: list[dict]) -> str | None:
        """Return a local-model advisory, or None when local inference is unavailable."""
        if not self.is_configured():
            return None
        payload = {
            "model": self.model,
            "stream": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are LMLM, an agricultural decision-support assistant. "
                        "Use only the supplied farm measurements and crop screening results. "
                        "Explain uncertainty, do not invent weather or soil facts, and do not "
                        "present this screening score as a guaranteed yield or diagnosis. "
                        "Recommend local soil testing and extension advice where appropriate."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"farm_conditions": conditions, "crop_screening": recommendations},
                        ensure_ascii=False,
                    ),
                },
            ],
            "options": {"temperature": 0.2},
        }
        request = Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                result = json.loads(response.read().decode("utf-8"))
            message = result.get("message", {})
            content = message.get("content") if isinstance(message, dict) else None
            return content.strip() if isinstance(content, str) and content.strip() else None
        except (OSError, URLError, TimeoutError, ValueError, json.JSONDecodeError):
            return None

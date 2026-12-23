"""Gọi Gemini qua REST. Đổi mô hình thì chỉ cần viết một hàm cùng chữ ký với `Gemini.__call__`."""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
RETRY = (429, 500, 503)


class LLMError(RuntimeError):
    pass


def load_env(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.partition("=")
        if sep and not name.lstrip().startswith("#"):
            os.environ[name.strip()] = value.strip().strip("\"'")


class Gemini:
    def __init__(self, pause: float = 4.0, retries: int = 4):
        load_env()
        self.key = os.environ.get("GEMINI_API_KEY", "")
        self.model = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
        if not self.key:
            raise LLMError("thiếu GEMINI_API_KEY trong file .env")
        self.pause, self.retries, self.last = pause, retries, 0.0

    def __call__(self, system: str, contents: list[dict], tools: list[dict]) -> tuple[dict, dict]:
        """Trả về (nội dung mô hình trả lời, số token)."""
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "tools": [{"functionDeclarations": tools}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
            "generationConfig": {"temperature": 0},
        }
        data = self.post(json.dumps(body).encode())
        try:
            content = data["candidates"][0]["content"]
            content["parts"]  # có lúc mô hình trả về content rỗng
        except (KeyError, IndexError) as e:
            raise LLMError(f"Gemini không trả nội dung: {json.dumps(data)[:300]}") from e
        return content, data.get("usageMetadata", {})

    def post(self, body: bytes) -> dict:
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.key}
        request = urllib.request.Request(URL.format(self.model), data=body, headers=headers)
        for attempt in range(self.retries + 1):
            time.sleep(max(0.0, self.last + self.pause - time.monotonic()))
            self.last = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    return json.load(response)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                problem = f"HTTP {e.code}: {detail[:300]}"
                if "PerDay" in detail:  # chờ vài giây cũng vô ích
                    raise LLMError(f"đã hết quota trong ngày của {self.model}") from None
                if e.code not in RETRY:
                    raise LLMError(problem) from None
            except (OSError, HTTPException) as e:  # mất mạng, quá giờ hoặc đứt giữa chừng
                problem = f"không kết nối được: {e!r}"
            if attempt < self.retries:
                wait = 5 * 2**attempt
                print(f"Gemini bận, {wait} giây nữa thử lại ({problem[:40]})", file=sys.stderr)
                time.sleep(wait)
        raise LLMError(problem)

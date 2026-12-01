"""Ollama model management: list, pull, remove, inspect, switch, benchmark.

Uses only the local Ollama HTTP API. Nothing here requires an internet
connection except ``pull`` (downloading a new model).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from config import Settings

#: Models that are good coding candidates for 16 GB CPU-only laptops.
RECOMMENDED = {
    "qwen2.5-coder:3b": {
        "why": "Best measured throughput here (~8.4 tok/s) and the smallest good coder.",
        "ram_gb": 3.0,
        "tools": True,
    },
    "qwen2.5-coder:7b": {
        "why": "Clearly better code quality, roughly half the speed of the 3B.",
        "ram_gb": 5.5,
        "tools": True,
    },
    "qwen3:4b": {
        "why": "Newer reasoning model; slower here and chatty for tool use.",
        "ram_gb": 3.5,
        "tools": True,
    },
    "qwen3.5:9b": {
        "why": "Too slow on this CPU for an agent loop (~3 tok/s), large RAM footprint.",
        "ram_gb": 7.5,
        "tools": True,
    },
}


class OllamaError(RuntimeError):
    """Raised when the local Ollama server cannot be reached or errors out."""


@dataclass
class ModelInfo:
    name: str
    size_bytes: int
    parameter_size: str = ""
    quantization: str = ""
    family: str = ""
    context_length: int = 0
    capabilities: list[str] | None = None

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / (1024**3), 2)

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "size_gb": self.size_gb,
            "parameters": self.parameter_size,
            "quantization": self.quantization,
            "family": self.family,
            "context_length": self.context_length,
            "capabilities": self.capabilities or [],
        }


class ModelManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.host = settings.ollama_host.rstrip("/")

    # -- HTTP helpers --------------------------------------------------------
    def _request(self, path: str, payload: dict | None = None, timeout: int = 60) -> dict:
        url = f"{self.host}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.URLError as exc:
            raise OllamaError(
                "Cannot reach Ollama at {}. Start it with 'ollama serve' or launch the "
                "Ollama app from the Start menu. ({}).".format(self.host, exc)
            ) from exc
        except TimeoutError as exc:
            raise OllamaError(f"Ollama timed out on {path}") from exc
        return json.loads(body) if body else {}

    def _stream_lines(self, path: str, payload: dict):
        request = urllib.request.Request(
            f"{self.host}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=600) as response:
            for line in response:
                line = line.strip()
                if line:
                    yield json.loads(line.decode("utf-8"))

    # -- status --------------------------------------------------------------
    def is_available(self) -> bool:
        try:
            self._request("/api/version", timeout=5)
            return True
        except (OllamaError, json.JSONDecodeError):
            return False

    def version(self) -> str:
        try:
            return self._request("/api/version", timeout=5).get("version", "unknown")
        except (OllamaError, json.JSONDecodeError):
            return "unavailable"

    def list_models(self) -> list[ModelInfo]:
        raw = self._request("/api/tags")
        models = []
        for item in raw.get("models", []):
            details = item.get("details", {})
            models.append(
                ModelInfo(
                    name=item.get("name", ""),
                    size_bytes=int(item.get("size", 0)),
                    parameter_size=details.get("parameter_size", ""),
                    quantization=details.get("quantization_level", ""),
                    family=details.get("family", ""),
                    context_length=int(details.get("context_length", 0) or 0),
                    capabilities=item.get("capabilities", []),
                )
            )
        return sorted(models, key=lambda m: m.name)

    def model_names(self) -> list[str]:
        return [m.name for m in self.list_models()]

    def show(self, name: str) -> dict:
        return self._request("/api/show", {"name": name})

    def running(self) -> list[dict]:
        try:
            return self._request("/api/ps").get("models", [])
        except (OllamaError, json.JSONDecodeError):
            return []

    # -- lifecycle -----------------------------------------------------------
    def pull(self, name: str, progress: Callable[[str], None] | None = None) -> str:
        last = ""
        for event in self._stream_lines("/api/pull", {"name": name, "stream": True}):
            status = event.get("status", "")
            total = event.get("total") or 0
            completed = event.get("completed") or 0
            if total:
                pct = int(completed * 100 / total)
                line = f"{status} {pct}%"
            else:
                line = status
            if line != last and progress:
                progress(line)
            last = line
            if event.get("error"):
                raise OllamaError(str(event["error"]))
        return name

    def delete(self, name: str) -> None:
        self._request("/api/delete", {"name": name}, timeout=60)

    def unload(self, name: str) -> None:
        """Ask Ollama to release the model from RAM immediately."""
        self._request("/api/generate", {"model": name, "keep_alive": 0}, timeout=60)

    def set_active(self, name: str) -> None:
        if name not in self.model_names():
            raise OllamaError(f"Model '{name}' is not installed. Pull it first.")
        self.settings.set_active_model(name)

    def active(self) -> str:
        return self.settings.active_model()

    # -- benchmarking --------------------------------------------------------
    def benchmark(self, name: str, num_predict: int = 110) -> dict:
        """Measure load time, TTFT and throughput for one model."""
        self.unload(name)
        time.sleep(0.5)
        options = {
            "temperature": 0.2,
            "num_predict": num_predict,
            "num_thread": self.settings.num_thread,
            "num_ctx": self.settings.num_ctx,
        }
        prompt = (
            "Write a Python function that returns the sum of squares of a list "
            "of integers. Return only the code."
        )
        started = time.time()
        result = self._request(
            "/api/chat",
            {
                "model": name,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "keep_alive": self.settings.keep_alive,
                "options": options,
            },
            timeout=900,
        )
        wall = time.time() - started
        load_s = result.get("load_duration", 0) / 1e9
        prompt_s = result.get("prompt_eval_duration", 0) / 1e9
        eval_s = result.get("eval_duration", 0) / 1e9
        eval_count = result.get("eval_count", 0)
        return {
            "model": name,
            "total_s": round(wall, 2),
            "load_s": round(load_s, 2),
            "ttft_s": round(load_s + prompt_s, 2),
            "generated_tokens": eval_count,
            "tok_per_s": round(eval_count / eval_s, 2) if eval_s else 0.0,
            "num_thread": self.settings.num_thread,
            "num_ctx": self.settings.num_ctx,
        }

    def recommend(self) -> dict:
        installed = set(self.model_names())
        candidates = [
            {"model": name, **meta, "installed": name in installed}
            for name, meta in RECOMMENDED.items()
        ]
        available = [c for c in candidates if c["installed"]]
        best = None
        if available:
            best = max(available, key=lambda c: (c["tools"], -c["ram_gb"]))
        return {"candidates": candidates, "best_installed": best}

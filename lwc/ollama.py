"""Local model access through Ollama. Loopback only, no cloud calls."""
from __future__ import annotations

import base64
import json
import socket
import urllib.error
import urllib.request


class OllamaError(RuntimeError):
    pass


class Ollama:
    def __init__(self, url: str = "http://127.0.0.1:11434", timeout: int = 420):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.last_stats: dict = {}

    def _post(self, path: str, payload: dict, timeout: int | None = None) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}{path}", data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (socket.timeout, TimeoutError) as exc:
            raise OllamaError(
                f"Ollama did not answer in {timeout or self.timeout}s. The model may be loading, or the "
                "GPU is busy with another program. Release GPU memory and try again."
            ) from exc
        except urllib.error.URLError as exc:
            raise OllamaError(f"Cannot reach Ollama at {self.url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Ollama returned invalid JSON: {exc}") from exc

    def _get(self, path: str) -> dict:
        try:
            with urllib.request.urlopen(f"{self.url}{path}", timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise OllamaError(f"Cannot reach Ollama at {self.url}: {exc}") from exc

    def available(self) -> bool:
        try:
            self._get("/api/tags")
            return True
        except OllamaError:
            return False

    def models(self) -> list[dict]:
        """Installed models with their capabilities (vision, completion, tools)."""
        out = []
        try:
            tags = self._get("/api/tags")
        except OllamaError:
            return out
        for model in tags.get("models", []):
            name = model.get("name", "")
            caps = model.get("capabilities") or []
            if not caps:
                try:
                    caps = self._post("/api/show", {"model": name}).get("capabilities", [])
                except OllamaError:
                    caps = []
            out.append(
                {
                    "name": name,
                    "size_gb": round(model.get("size", 0) / 1e9, 1),
                    "capabilities": caps,
                }
            )
        return out

    def generate(
        self,
        model: str,
        prompt: str,
        *,
        images: list[str] | None = None,
        system: str | None = None,
        json_mode: bool = False,
        num_predict: int = 900,
        temperature: float = 0.2,
        keep_loaded: bool = False,
        num_ctx: int | None = 4096,
    ) -> str:
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": {"temperature": temperature, "num_predict": num_predict},
            "keep_alive": "30m" if keep_loaded else 0,
        }
        if num_ctx:
            # The model default is a very large context. A small context keeps the KV
            # cache small, so the model fits in 8 GB of VRAM instead of spilling to CPU.
            payload["options"]["num_ctx"] = int(num_ctx)
        if system:
            payload["system"] = system
        if images:
            try:
                payload["images"] = [encode_image(path) for path in images]
            except OllamaError as exc:
                self.last_stats = {"error": str(exc)}
                raise
        if json_mode:
            payload["format"] = "json"
        try:
            result = self._post("/api/generate", payload)
        except OllamaError:
            # Older Ollama builds reject the "think" field; retry without it.
            payload.pop("think", None)
            result = self._post("/api/generate", payload)
        self.last_stats = {
            "model": model,
            "total_s": round(result.get("total_duration", 0) / 1e9, 2),
            "load_s": round(result.get("load_duration", 0) / 1e9, 2),
            "prompt_tokens": result.get("prompt_eval_count"),
            "output_tokens": result.get("eval_count"),
            "generation_s": round(result.get("eval_duration", 0) / 1e9, 2),
        }
        text = (result.get("response") or "").strip()
        if not text and result.get("thinking"):
            text = str(result["thinking"]).strip()
        return text

    def loaded_models(self) -> list[str]:
        """Models that Ollama already holds in memory right now."""
        try:
            return [m.get("name", "") for m in self._get("/api/ps").get("models", [])]
        except OllamaError:
            return []

    def loaded_context(self, model: str) -> int | None:
        """Context size of the running copy of a model, if it is loaded."""
        try:
            for entry in self._get("/api/ps").get("models", []):
                if entry.get("name") == model:
                    return entry.get("context_length")
        except OllamaError:
            return None
        return None

    def ensure_context(self, model: str, num_ctx: int) -> bool:
        """Unload a running copy that uses a much larger context than we need.

        Ollama can keep a previously loaded copy with its own context. That copy can
        need far more VRAM, so the model spills onto the CPU and every answer becomes
        slow. Unloading forces a cheap reload with the context we ask for.
        Returns True when an unload happened.
        """
        current = self.loaded_context(model)
        if current and num_ctx and current > num_ctx * 1.5:
            try:
                self._post("/api/generate", {"model": model, "prompt": "", "keep_alive": 0})
            except OllamaError:
                return False
            return True
        return False

    def unload(self) -> None:
        """Ask Ollama to release the model from GPU memory."""
        for model in self.models():
            try:
                self._post("/api/generate", {"model": model["name"], "keep_alive": 0, "prompt": ""})
            except OllamaError:
                pass


def encode_image(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return base64.b64encode(handle.read()).decode("ascii")
    except OSError as exc:
        raise OllamaError(f"Cannot read the screenshot: {exc}") from exc


def extract_json(text: str) -> dict:
    """Outermost JSON object in a model reply. Never raises. See parse_json."""
    return parse_json(text)[0]


def parse_json(text: str) -> tuple[dict, bool]:
    """Return (object, was_truncated).

    A cut-off reply used to yield a balanced *nested* fragment, which looked like
    a valid answer with most data missing. Now the outermost object is used, and a
    reply that ends before its closing brace is repaired by closing the open
    strings/arrays/objects. The second value tells the caller the answer is partial.
    """
    if not text:
        return {}, False
    start = text.find("{")
    if start == -1:
        return {}, False
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            stack.append(char)
        elif char in "]}":
            if stack:
                stack.pop()
            if not stack:
                try:
                    return json.loads(text[start : index + 1]), False
                except json.JSONDecodeError:
                    break

    repaired = _repair(text[start:])
    if repaired is None:
        return {}, True
    return repaired, True


def _repair(fragment: str) -> dict | None:
    """Close a truncated JSON object so the complete leading fields survive."""
    depth_stack: list[str] = []
    in_string = False
    escaped = False
    last_complete = 0
    for index, char in enumerate(fragment):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth_stack.append("}" if char == "{" else "]")
        elif char in "]}":
            if depth_stack:
                depth_stack.pop()
            last_complete = index + 1

    candidates = []
    for cut in (last_complete, len(fragment)):
        piece = fragment[:cut].rstrip().rstrip(",")
        attempt = piece
        closers = list(reversed(depth_stack))
        for closer in closers:
            attempt += closer
        candidates.append(attempt)
        # Also try dropping the final partial key/value pair.
        if ":" in piece:
            trimmed = piece[: piece.rfind(",")] if "," in piece else piece[: piece.rfind(":")]
            attempt2 = trimmed.rstrip().rstrip(",")
            for closer in closers:
                attempt2 += closer
            candidates.append(attempt2)
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None

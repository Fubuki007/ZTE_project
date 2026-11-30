#!/usr/bin/env python3
"""
Stdlib OpenAI-compatible LLM Client with Native Tool Calling, Deterministic Replay Logging,
and Zero-Secret-Leakage Credential Loading (reads env or ~/.agentic_ran_llm.env).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import fcntl
except ImportError:
    fcntl = None  # Windows fallback


def load_llm_env() -> Tuple[str, str, str]:
    """Load (base_url, model, api_key) from process env or untracked ~/.agentic_ran_llm.env."""
    env_file = Path.home() / ".agentic_ran_llm.env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and k not in os.environ:
                os.environ[k] = v

    base_url = os.environ.get("LLM_BASE_URL", "https://token.sensenova.cn/v1").rstrip("/")
    model = os.environ.get("LLM_MODEL", "sensenova-6.8-flash-lite")
    api_key = os.environ.get("LLM_API_KEY", "")
    if not api_key:
        raise RuntimeError("Missing LLM_API_KEY in environment or ~/.agentic_ran_llm.env")
    return base_url, model, api_key


class LLMClient:
    """OpenAI-compatible client supporting native tool_calls, replay caching, and full metrics."""

    def __init__(
        self,
        trace_path: Optional[Path] = None,
        cache_path: Optional[Path] = None,
        timeout_s: float = 45.0,
        thinking_mode: Optional[str] = None,
        min_interval_s: float = 0.25,
        rate_lock_path: Optional[Path] = None,
    ):
        self.base_url, self.model, self._api_key = load_llm_env()
        self.trace_path = Path(trace_path) if trace_path else None
        self.cache_path = Path(cache_path) if cache_path else None
        self.rate_lock_path = Path(rate_lock_path) if rate_lock_path else None
        self.timeout_s = timeout_s
        if thinking_mode is None:
            self.thinking_mode = os.environ.get(
                "LLM_THINKING_MODE",
                "disabled" if "sensenova" in self.model.lower() else "default",
            )
        else:
            self.thinking_mode = thinking_mode
        self.min_interval_s = float(min_interval_s)
        self._last_live_call_ts = 0.0
        self._cache: Dict[str, Dict[str, Any]] = {}
        if self.cache_path and self.cache_path.exists():
            for line in self.cache_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if "key" in rec and "result" in rec:
                        self._cache[rec["key"]] = rec["result"]
                except json.JSONDecodeError:
                    pass

        self.total_calls = 0
        self.cache_hits = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_reasoning_tokens = 0
        self.latencies_ms: List[float] = []

    def _cache_key(self, body: Dict[str, Any]) -> str:
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
        max_tokens: int = 512,
        temperature: float = 0.0,
        tag: str = "generic",
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if self.thinking_mode == "disabled":
            body["thinking"] = {"type": "disabled"}
        elif self.thinking_mode == "enabled":
            body["thinking"] = {"type": "enabled"}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"

        ckey = self._cache_key(body)
        if ckey in self._cache:
            self.cache_hits += 1
            cached = dict(self._cache[ckey])
            cached["from_cache"] = True
            return cached

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

        last_err: Optional[Exception] = None
        for attempt in range(10):
            try:
                if self.rate_lock_path and fcntl is not None:
                    self.rate_lock_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.rate_lock_path.open("a+", encoding="utf-8") as lf:
                        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                        try:
                            lf.seek(0)
                            prev = lf.read().strip()
                            last_ts = float(prev) if prev else 0.0
                            gap = self.min_interval_s - (time.time() - last_ts)
                            if gap > 0:
                                time.sleep(gap)
                            t0 = time.perf_counter()
                            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                                raw_resp = json.loads(resp.read().decode("utf-8"))
                            dt_ms = (time.perf_counter() - t0) * 1000.0
                            lf.seek(0)
                            lf.truncate()
                            lf.write(f"{time.time():.6f}")
                            lf.flush()
                        finally:
                            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
                else:
                    now = time.perf_counter()
                    wait_gap = self.min_interval_s - (now - self._last_live_call_ts)
                    if wait_gap > 0:
                        time.sleep(wait_gap)
                    t0 = time.perf_counter()
                    self._last_live_call_ts = t0
                    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                        raw_resp = json.loads(resp.read().decode("utf-8"))
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                msg = raw_resp["choices"][0]["message"]
                usage = raw_resp.get("usage", {})
                p_tok = int(usage.get("prompt_tokens", 0) or 0)
                c_tok = int(usage.get("completion_tokens", 0) or 0)
                r_tok = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0)

                result = {
                    "model": raw_resp.get("model", self.model),
                    "content": msg.get("content") or "",
                    "tool_calls": msg.get("tool_calls") or [],
                    "finish_reason": raw_resp["choices"][0].get("finish_reason", ""),
                    "prompt_tokens": p_tok,
                    "completion_tokens": c_tok,
                    "reasoning_tokens": r_tok,
                    "latency_ms": round(dt_ms, 2),
                    "from_cache": False,
                }
                self.total_calls += 1
                self.total_prompt_tokens += p_tok
                self.total_completion_tokens += c_tok
                self.total_reasoning_tokens += r_tok
                self.latencies_ms.append(dt_ms)

                if self.cache_path:
                    self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.cache_path.open("a", encoding="utf-8") as cf:
                        cf.write(json.dumps({"key": ckey, "tag": tag, "result": result}, ensure_ascii=False) + "\n")
                    self._cache[ckey] = result

                if self.trace_path:
                    self.trace_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.trace_path.open("a", encoding="utf-8") as tf:
                        tf.write(json.dumps({
                            "tag": tag,
                            "model": result["model"],
                            "messages": messages,
                            "tool_calls": result["tool_calls"],
                            "content": result["content"],
                            "finish_reason": result["finish_reason"],
                            "prompt_tokens": p_tok,
                            "completion_tokens": c_tok,
                            "reasoning_tokens": r_tok,
                            "latency_ms": result["latency_ms"],
                        }, ensure_ascii=False) + "\n")
                return result
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (429, 500, 502, 503, 504):
                    backoff = min(30.0, 2.0 * (1.7 ** attempt)) + random.uniform(0.2, 1.0)
                    time.sleep(backoff)
                    continue
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="replace")[:300]
                except Exception:
                    pass
                raise RuntimeError(f"LLM HTTP {e.code}: {err_body}") from e
            except Exception as e:
                last_err = e
                backoff = min(20.0, 1.5 * (1.6 ** attempt)) + random.uniform(0.1, 0.7)
                time.sleep(backoff)

        raise RuntimeError(f"LLM request failed after retries: {last_err!r}")

    def summary(self) -> Dict[str, Any]:
        lats = sorted(self.latencies_ms)
        def pct(p: float) -> float:
            if not lats:
                return 0.0
            idx = min(len(lats) - 1, max(0, int(p * len(lats)) - 1))
            return round(lats[idx], 2)
        return {
            "model": self.model,
            "base_url": self.base_url,
            "thinking_mode": self.thinking_mode,
            "live_calls": self.total_calls,
            "cache_hits": self.cache_hits,
            "prompt_tokens": self.total_prompt_tokens,
            "completion_tokens": self.total_completion_tokens,
            "reasoning_tokens": self.total_reasoning_tokens,
            "latency_p50_ms": pct(0.50),
            "latency_p95_ms": pct(0.95),
            "latency_max_ms": round(max(lats), 2) if lats else 0.0,
        }

"""调用审查模型：OpenAI 兼容接口（百炼兼容模式等）。只做一次请求、返回原文，不带工具，不是 Agent。

环境变量：
  SANDBOX_REVIEW_BASE_URL   接口地址，例如百炼兼容模式的 https://dashscope.aliyuncs.com/compatible-mode/v1
  SANDBOX_REVIEW_API_KEY    密钥；没设时用 DASHSCOPE_API_KEY。只从环境变量读，不写进代码和缓存
  SANDBOX_REVIEW_MODEL      模型名，默认 qwen3.8-flash
  SANDBOX_REVIEW_JSON_MODE  设为 0 时不发 response_format（接口不支持时用）
"""
from __future__ import annotations

import os
import time

import httpx


class ReviewUnavailable(Exception):
    """审查模型调用失败（网络、限流、服务端错误），重试后仍失败。"""


class HttpReviewer:
    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None,
                 timeout: float = 60.0):
        self.model = model or os.environ.get("SANDBOX_REVIEW_MODEL") or "qwen3.8-flash"
        self.base_url = (base_url or os.environ.get("SANDBOX_REVIEW_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or os.environ.get("SANDBOX_REVIEW_API_KEY") or os.environ.get("DASHSCOPE_API_KEY") or ""
        self.json_mode = os.environ.get("SANDBOX_REVIEW_JSON_MODE", "1") != "0"
        self.timeout = timeout
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
        if not self.base_url or not self.api_key:
            raise ReviewUnavailable("SANDBOX_REVIEW_BASE_URL and SANDBOX_REVIEW_API_KEY are required")

    def ask(self, system: str, user: str) -> str:
        body = {"model": self.model, "temperature": 0,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.api_key}"}
        error = ""
        for wait in (0, 2, 5):
            time.sleep(wait)
            try:
                response = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=headers,
                                      timeout=self.timeout, trust_env=False)
            except httpx.HTTPError as failure:
                error = f"{type(failure).__name__}: {failure}"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                error = f"HTTP {response.status_code}"
                continue
            if response.status_code != 200:
                raise ReviewUnavailable(f"HTTP {response.status_code}: {response.text[:200]}")
            data = response.json()
            usage = data.get("usage") or {}
            self.usage["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            self.usage["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            self.usage["calls"] += 1
            return data["choices"][0]["message"]["content"] or ""
        raise ReviewUnavailable(error)


class FakeReviewer:
    """测试用：按题号返回预设的回答，不联网。answers 可以是字典，也可以是根据用户消息生成回答的函数。"""

    def __init__(self, answers=None, model: str = "fake", raw: str | None = None, fail: int = 0):
        self.answers, self.model, self.raw, self.fail = answers or {}, model, raw, fail
        self.calls = 0

    def ask(self, system: str, user: str) -> str:
        import json
        self.calls += 1
        if self.calls <= self.fail:
            raise ReviewUnavailable("fake failure")
        if self.raw is not None:
            return self.raw
        answers = self.answers(user) if callable(self.answers) else self.answers
        return json.dumps({"answers": answers}, ensure_ascii=False)

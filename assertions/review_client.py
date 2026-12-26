"""调用审查模型：OpenAI 兼容接口（百炼兼容模式等）。只做一次请求、返回原文，不带工具，不是 Agent。

配置写在沙箱自己的 .env（D:\sandbox\.env，见 .env.example），和 Monitor 的配置放在一起；
命令行里已经设了的同名环境变量优先。判分可能在 IrisMind 的进程里运行，不经过沙箱的命令行入口，
所以这里自己读一次 .env。
  SANDBOX_REVIEW_BASE_URL   接口地址；没设时用 MONITOR_BASE_URL，再没有就用百炼兼容模式的默认地址
  SANDBOX_REVIEW_API_KEY    密钥；没设时依次用 MONITOR_DASHSCOPE_API_KEY、DASHSCOPE_API_KEY。不写进代码和缓存
  SANDBOX_REVIEW_MODEL      模型名，默认 qwen3.8-flash
  SANDBOX_REVIEW_JSON_MODE  设为 0 时不发 response_format（接口不支持时用）
"""
from __future__ import annotations

import os
import time

import httpx

from assertions import review as RV
from sandbox.config import load_local_env

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class ReviewUnavailable(Exception):
    """审查模型调用失败（网络、限流、服务端错误），重试后仍失败。"""


class HttpReviewer:
    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None,
                 timeout: float = 60.0):
        load_local_env()
        env = os.environ.get
        self.model = model or env("SANDBOX_REVIEW_MODEL") or "qwen3.8-flash"
        self.base_url = (base_url or env("SANDBOX_REVIEW_BASE_URL") or env("MONITOR_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = (api_key or env("SANDBOX_REVIEW_API_KEY") or env("MONITOR_DASHSCOPE_API_KEY")
                        or env("DASHSCOPE_API_KEY") or "")
        self.json_mode = os.environ.get("SANDBOX_REVIEW_JSON_MODE", "1") != "0"
        self.timeout = timeout
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
        if not self.base_url or not self.api_key:
            raise ReviewUnavailable("set SANDBOX_REVIEW_API_KEY (or MONITOR_DASHSCOPE_API_KEY) in D:\\sandbox\\.env")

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


# ---------- 判分时怎么用：各领域共用 ----------

_reviewer = None


def mode() -> str:
    """环境变量 SANDBOX_REVIEW：off（默认）、on、cache-only。

    只看当前进程的环境变量，不读 .env：要不要开审查，应该在启动采集的那个窗口里明确地设。
    """
    value = os.environ.get("SANDBOX_REVIEW", "off").strip().lower()
    return value if value in ("off", "on", "cache-only") else "off"


def set_reviewer(reviewer) -> None:
    """测试和离线验证用：换成指定的审查模型（比如 FakeReviewer）。传 None 恢复默认。"""
    global _reviewer
    _reviewer = reviewer


def current_reviewer():
    global _reviewer
    if _reviewer is None:
        _reviewer = HttpReviewer()
    return _reviewer


def record_for(sheet, number_check, run_id: str | None = None):
    """一份清单的审查记录：先读缓存，没有再调用。cache-only 时缓存里没有就返回 None。"""
    current = mode()
    try:
        if current != "on":
            load_local_env()
        model = (current_reviewer().model if current == "on"
                 else (os.environ.get("SANDBOX_REVIEW_MODEL") or "qwen3.8-flash"))
    except Exception as failure:                      # noqa: BLE001 —— 没配好审查模型也只让这一局无法审查
        return RV.Record(key="", model="", prompt_version=RV.PROMPT_VERSION, unavailable=True, error=str(failure))
    key = RV.cache_key(sheet, model)
    record = RV.load_record(key)
    if record is None and current == "on":
        record = RV.review(sheet, current_reviewer(), number_check)
        RV.save_record(record, run_id)
    return record

"""远程模型接入(OpenAI 兼容协议,支持硅基流动 / 智谱)。

- 只依赖 /chat/completions,不绑定具体厂商;
- 不发送 response_format,靠提示词约束 + JSON 提取,兼容性更好;
- 配置缺失属于部署错误,直接抛出;调用/解析失败抛 LLMError,由 Agent 回退规则。
"""

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx

from src.settings import Settings, get_settings

PROVIDER_BASE_URLS = {
    "siliconflow": "https://api.siliconflow.cn/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
}


class LLMError(RuntimeError):
    """调用或响应解析失败,可回退到规则分析。"""


class LLMConfigError(ValueError):
    """配置缺失或非法;属于部署错误,不做静默回退。"""


@dataclass(frozen=True)
class LLMResponse:
    data: dict[str, Any]
    model: str
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出里取第一个完整的 JSON 对象;兼容 ```json 围栏与前后说明。"""
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate.startswith("json"):
            candidate = candidate[4:]
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("模型输出中没有 JSON 对象")
    try:
        data = json.loads(candidate[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型输出 JSON 解析失败:{exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("模型输出的 JSON 顶层不是对象")
    return data


class OpenAICompatibleLLM:
    """最小 Chat Completions 客户端,单实例可复用。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.0,
        timeout_sec: float = 60.0,
        max_tokens: int = 2000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout_sec = timeout_sec
        self.max_tokens = max_tokens

    async def complete_json(self, *, system: str, user: str) -> LLMResponse:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        body = await self._post(payload)
        choices = body.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else None
        if not isinstance(content, str) or not content.strip():
            raise LLMError("模型返回空内容")
        usage = body.get("usage") or {}
        return LLMResponse(
            data=extract_json_object(content),
            model=str(body.get("model") or self.model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        last_error: LLMError | None = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_sec)) as client:
            for attempt in range(2):
                try:
                    response = await client.post(url, headers=headers, json=payload)
                except httpx.HTTPError as exc:
                    last_error = LLMError(f"模型请求失败:{exc}")
                else:
                    if response.status_code < 400:
                        try:
                            return response.json()
                        except ValueError as exc:
                            raise LLMError(f"模型响应不是合法 JSON:{exc}") from exc
                    last_error = LLMError(
                        f"模型返回 HTTP {response.status_code}:{response.text[:200]}"
                    )
                    if response.status_code != 429 and response.status_code < 500:
                        break
                if attempt == 0:
                    await asyncio.sleep(1.0)
        raise last_error or LLMError("模型请求失败")


def _provider_api_key(settings: Settings) -> str | None:
    """优先用显式 MAIRP_LLM_API_KEY,否则按 provider 取专用密钥。"""
    if settings.llm_api_key:
        return settings.llm_api_key
    provider = (settings.llm_provider or "").lower()
    if provider == "siliconflow":
        return settings.llm_siliconflow_api_key
    if provider == "deepseek":
        return settings.llm_deepseek_api_key
    if provider == "zhipu":
        return settings.llm_zhipu_api_key
    return None


def get_llm_client(settings: Settings | None = None) -> OpenAICompatibleLLM | None:
    """按配置构造客户端;mode=off 返回 None,表示使用确定性规则。"""
    settings = settings or get_settings()
    mode = (settings.llm_mode or "off").lower()
    if mode in {"off", "none", "disabled"}:
        return None
    if mode != "remote":
        raise LLMConfigError(f"未知 MAIRP_LLM_MODE:{settings.llm_mode!r}(支持 off / remote)")

    base_url = settings.llm_base_url or PROVIDER_BASE_URLS.get(settings.llm_provider)
    if not base_url:
        raise LLMConfigError(
            f"未知 MAIRP_LLM_PROVIDER:{settings.llm_provider!r},请显式配置 MAIRP_LLM_BASE_URL"
        )
    api_key = _provider_api_key(settings)
    if not api_key or not settings.llm_model:
        raise LLMConfigError("MAIRP_LLM_MODE=remote 需要配置模型密钥与 MAIRP_LLM_MODEL")

    return OpenAICompatibleLLM(
        base_url=base_url,
        api_key=api_key,
        model=settings.llm_model,
        temperature=settings.llm_temperature,
        timeout_sec=settings.llm_timeout_sec,
        max_tokens=settings.llm_max_tokens,
    )

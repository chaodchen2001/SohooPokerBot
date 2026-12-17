"""LLM provider metadata and live model-list lookup.

Only DeepSeek and Qwen (DashScope's OpenAI-compatible endpoint) are supported in
v0.4.  Both use an OpenAI-compatible ``/chat/completions`` API; model listing is
best effort because not every compatible provider exposes ``/models``.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    base_url: str
    default_model: str
    env_var: str
    fallback_models: Tuple[str, ...]


PROVIDERS: Dict[str, ProviderSpec] = {
    "deepseek": ProviderSpec(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        default_model="deepseek-chat",
        env_var="MY_DS_APIKEY",
        fallback_models=("deepseek-chat", "deepseek-reasoner"),
    ),
    "qwen": ProviderSpec(
        id="qwen",
        label="通义千问 / DashScope",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        env_var="DASHSCOPE_API_KEY",
        fallback_models=(
            "qwen-plus",
            "qwen-max",
            "qwen-turbo",
            "qwen3-max",
            "qwen3-plus",
            "qwen3-turbo",
        ),
    ),
}


def get_provider(provider: str) -> ProviderSpec:
    key = (provider or "").strip().lower()
    spec = PROVIDERS.get(key)
    if spec is None:
        raise ValueError(f"unsupported provider: {provider!r}")
    return spec


def effective_model(provider: str, model: Optional[str], thinking: bool) -> str:
    """Map the thinking-depth toggle to the provider's model/parameter model.

    DeepSeek exposes reasoning as the separate ``deepseek-reasoner`` model.
    Qwen's thinking mode is controlled by ``enable_thinking`` in the request;
    its selected model is kept unchanged (see AIDecisionAdvisor._call_api).
    """
    spec = get_provider(provider)
    selected = (model or "").strip() or spec.default_model
    if spec.id == "deepseek" and thinking:
        return "deepseek-reasoner"
    return selected


def _extract_model_ids(payload: object) -> List[str]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    ids: List[str] = []
    for item in data:
        if isinstance(item, dict):
            value = item.get("id") or item.get("model") or item.get("name")
        else:
            value = item
        if isinstance(value, str) and value.strip() and value not in ids:
            ids.append(value.strip())
    return ids


def fetch_models(
    provider: str,
    api_key: str,
    timeout: float = 8.0,
) -> Dict[str, object]:
    """Query the provider for available models.

    Returns ``{"models": [...], "source": "api"|"fallback", "warning": str}``.
    Raises ValueError when the provider is unknown and no API key is available.
    """
    spec = get_provider(provider)
    key = (api_key or "").strip()
    if not key:
        raise ValueError("API key is required to fetch the model list")
    url = spec.base_url.rstrip("/") + "/models"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": "sohoo/0.4.0",
        },
        method="GET",
    )
    warning = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
        models = _extract_model_ids(json.loads(raw))
        if models:
            return {"models": models, "source": "api", "warning": ""}
        warning = "provider returned no model ids"
    except (urllib.error.HTTPError, urllib.error.URLError, socket.timeout, TimeoutError, ValueError) as exc:
        warning = f"model list unavailable: {exc}"
    except Exception as exc:  # keep the settings page usable if a provider is odd
        warning = f"model list unavailable: {exc}"
    return {
        "models": list(spec.fallback_models),
        "source": "fallback",
        "warning": warning,
    }

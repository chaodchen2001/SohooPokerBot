"""Runtime AI config resolution shared by the CLI and web console."""
from __future__ import annotations

from typing import Optional

from .ai_advisor import AIConfig, DEFAULT_PROMPT_PATH
from .db import SohoDB, default_db_path
from .providers import PROVIDERS


def mask_api_key(key: Optional[str]) -> str:
    value = (key or "").strip()
    if not value:
        return ""
    if len(value) <= 8:
        return "••••" + value[-2:]
    return value[:3] + "…" + value[-4:]


def resolve_ai_config(
    db_path: Optional[str] = None,
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key_env: Optional[str] = None,
    timeout: Optional[float] = None,
    max_tokens: Optional[int] = None,
    prompt_path: Optional[str] = None,
    temperature: float = 0.2,
    cache_seconds: float = 8.0,
) -> AIConfig:
    """Resolve CLI overrides on top of settings saved by the web console.

    The web settings are applied to the next Bot start (as agreed in v0.4).
    API keys saved in SQLite are preferred; environment variables remain a
    fallback for users who do not want a key in the local database.
    """
    db = SohoDB(db_path or default_db_path())
    try:
        saved = db.get_ai_settings()
    finally:
        db.close()
    chosen_provider = (provider or saved["provider"] or "deepseek").strip().lower()
    if chosen_provider not in PROVIDERS:
        chosen_provider = "deepseek"
    spec = PROVIDERS[chosen_provider]
    selected_model = model or saved["models"].get(chosen_provider) or spec.default_model
    thinking = bool(saved["thinking"])
    base = base_url or spec.base_url
    env_name = api_key_env or spec.env_var
    direct_key = saved["api_keys"].get(chosen_provider) or None
    resolved_timeout = float(timeout if timeout is not None else saved["timeout"])
    resolved_max_tokens = int(max_tokens if max_tokens is not None else saved["max_tokens"])
    return AIConfig(
        api_key_env=env_name,
        direct_api_key=direct_key,
        base_url=base,
        model=selected_model,
        provider=chosen_provider,
        thinking=thinking,
        prompt_path=prompt_path or DEFAULT_PROMPT_PATH,
        timeout=resolved_timeout,
        temperature=temperature,
        max_tokens=resolved_max_tokens,
        cache_seconds=cache_seconds,
    )

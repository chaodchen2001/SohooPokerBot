"""Approximate LLM token pricing used by the web dashboard.

Prices are CNY per million tokens and are intentionally kept in one small
editable table.  They are estimates for display only; the provider's invoice or
console is authoritative.  Unknown models return ``None`` (unpriced).
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

# (input, output) CNY per 1,000,000 tokens.
PRICES_CNY_PER_M: Dict[Tuple[str, str], Tuple[float, float]] = {
    ("deepseek", "deepseek-chat"): (2.0, 8.0),
    ("deepseek", "deepseek-reasoner"): (4.0, 16.0),
    ("qwen", "qwen-plus"): (0.8, 2.0),
    ("qwen", "qwen-max"): (2.4, 9.6),
    ("qwen", "qwen-turbo"): (0.3, 0.6),
    ("qwen", "qwen3-max"): (2.4, 9.6),
    ("qwen", "qwen3-plus"): (0.8, 2.0),
    ("qwen", "qwen3-turbo"): (0.3, 0.6),
}

CURRENCY = "CNY"


def estimate_cost_cny(
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> Optional[float]:
    rates = PRICES_CNY_PER_M.get((provider, model))
    if rates is None:
        return None
    input_rate, output_rate = rates
    return (max(0, int(prompt_tokens)) * input_rate + max(0, int(completion_tokens)) * output_rate) / 1_000_000.0

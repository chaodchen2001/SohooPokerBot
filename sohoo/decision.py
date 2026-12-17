"""Shared decision record and engine interface.

The automation layer consumes only the executable action and (for a raise)
the game's bet preset.  The AI backend is the sole engine as of v0.3.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Protocol, Sequence, TYPE_CHECKING

if TYPE_CHECKING:  # avoid importing OpenCV/card templates for the AI module
    from .cards import Card

# The bet-sizing presets exposed by the game's bet panel.
PRESETS = ("1/2底池", "全底池", "2倍底池", "ALL IN")
ACTIONS = ("fold", "check_call", "raise")


@dataclass
class Decision:
    action: str  # fold | check_call | raise
    preset: Optional[str] = None  # 1/2底池 | 全底池 | 2倍底池 | ALL IN
    reason: str = ""
    # Execution metadata used by the v0.4 web console; not part of the action
    # contract and safe to leave at defaults.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    provider: str = ""
    model: str = ""
    cached: bool = False
    fallback: bool = False
    cost_cny: Optional[float] = None


class DecisionEngine(Protocol):
    """Minimal interface implemented by every decision backend."""

    def decide(
        self,
        hero: Sequence["Card"],
        board: Sequence["Card"],
        opponents: int,
        call_amount: Optional[float],
        *,
        pot: Optional[float] = None,
        can_raise: bool = True,
        raise_is_allin: bool = False,
        after_ratio: Optional[float] = None,
        position: Optional[str] = None,
        effective_stack: Optional[float] = None,
        my_stack: Optional[float] = None,
        live_players: Optional[int] = None,
        table: Optional[Dict[str, Any]] = None,
    ) -> Decision:
        ...

    def describe(self) -> str:
        ...

"""Factory for the interchangeable OpenSpiel and AI decision backends."""
from __future__ import annotations

from typing import Optional

from .advisor import OpenSpielAdvisor
from .ai_advisor import AIConfig, AIDecisionAdvisor
from .decision import DecisionEngine

DECISION_SYSTEMS = ("open_spiel", "ai")


def build_decision_engine(
    decision_system: str,
    level_bb: int,
    aggression: str = "normal",
    *,
    ai_config: Optional[AIConfig] = None,
    ai_fallback: bool = True,
) -> DecisionEngine:
    """Build the requested backend.

    OpenSpiel is always constructed so it can serve as the AI fallback when
    requested.  It is lightweight: the poker game itself is only loaded when
    an equity calculation is actually needed.
    """
    if decision_system not in DECISION_SYSTEMS:
        raise ValueError(f"unknown decision system: {decision_system!r}")
    open_spiel = OpenSpielAdvisor(level_bb, aggression=aggression)
    if decision_system == "open_spiel":
        return open_spiel
    if ai_config is None:
        raise ValueError("--decision ai requires an AIConfig")
    fallback = open_spiel if ai_fallback else None
    return AIDecisionAdvisor(ai_config, fallback=fallback)

"""AI decision engine using DeepSeek's OpenAI-compatible chat API.

The OpenSpiel engine remains available as a fallback.  This module only needs
the standard library; the API key is read from an environment variable and is
never written to logs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional, Sequence

from .decision import Decision, PRESETS

LOG = logging.getLogger("sohoo.ai")

DEFAULT_PROMPT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "prompts", "gto_system_prompt.md"
)
DEFAULT_API_KEY_ENV = "MY_DS_APIKEY"
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class AIDecisionError(RuntimeError):
    """Raised when the AI backend cannot produce a usable decision."""


@dataclass
class AIConfig:
    api_key_env: str = DEFAULT_API_KEY_ENV
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    prompt_path: Optional[str] = None
    timeout: float = 4.5
    temperature: float = 0.2
    max_tokens: int = 400
    cache_seconds: float = 8.0

    def resolved_prompt_path(self) -> str:
        return self.prompt_path or DEFAULT_PROMPT_PATH

    def api_key(self) -> str:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise AIDecisionError(
                f"API key environment variable {self.api_key_env} is not set"
            )
        return key


class AIDecisionAdvisor:
    """Decision engine backed by an OpenAI-compatible chat completion API."""

    def __init__(self, config: AIConfig, fallback: Optional[object] = None):
        self.config = config
        self.fallback = fallback
        self.api_key = config.api_key()
        self.prompt_path = config.resolved_prompt_path()
        if not os.path.isfile(self.prompt_path):
            raise AIDecisionError(f"AI system prompt file not found: {self.prompt_path}")
        self.base_url = config.base_url.rstrip("/")
        self.endpoint = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else self.base_url + "/chat/completions"
        )
        self._cache: Optional[tuple] = None

    def describe(self) -> str:
        fb = "open_spiel" if self.fallback is not None else "none"
        return (
            f"ai(model={self.config.model}, base_url={self.base_url}, "
            f"prompt={self.prompt_path}, fallback={fb})"
        )

    # --------------------------------------------------------------- public API
    def decide(
        self,
        hero: Sequence[Any],
        board: Sequence[Any],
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
        try:
            state = self._build_state(
                hero=hero,
                board=board,
                opponents=opponents,
                call_amount=call_amount,
                pot=pot,
                can_raise=can_raise,
                raise_is_allin=raise_is_allin,
                after_ratio=after_ratio,
                position=position,
                effective_stack=effective_stack,
                my_stack=my_stack,
                live_players=live_players,
                table=table,
            )
            system_prompt = self._load_system_prompt()
            state_json = json.dumps(
                state, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            cache_key = hashlib.sha256(
                (system_prompt + "\0" + state_json).encode("utf-8")
            ).hexdigest()
            if self.config.cache_seconds > 0 and self._cache is not None:
                cached_key, cached_at, cached_decision = self._cache
                if (
                    cached_key == cache_key
                    and time.monotonic() - cached_at <= self.config.cache_seconds
                ):
                    LOG.debug("using cached AI decision")
                    return replace(cached_decision)
            raw_content = self._call_api(system_prompt, state)
            decision = self._parse_decision(raw_content, state, hero=hero, board=board)
            if self.config.cache_seconds > 0:
                self._cache = (cache_key, time.monotonic(), decision)
            return replace(decision)
        except Exception as exc:
            if self.fallback is not None:
                LOG.warning(
                    "AI decision failed (%s: %s); falling back to %s",
                    type(exc).__name__,
                    str(exc)[:300],
                    getattr(self.fallback, "describe", lambda: "fallback")(),
                )
                return self.fallback.decide(
                    hero,
                    board,
                    opponents,
                    call_amount,
                    pot=pot,
                    can_raise=can_raise,
                    raise_is_allin=raise_is_allin,
                    after_ratio=after_ratio,
                    position=position,
                    effective_stack=effective_stack,
                    my_stack=my_stack,
                    live_players=live_players,
                    table=table,
                )
            raise AIDecisionError(str(exc)) from exc

    # ------------------------------------------------------------ request state
    def _load_system_prompt(self) -> str:
        try:
            with open(self.prompt_path, "r", encoding="utf-8") as fh:
                prompt = fh.read().strip()
        except OSError as exc:
            raise AIDecisionError(f"cannot read AI prompt {self.prompt_path}: {exc}") from exc
        if not prompt:
            raise AIDecisionError(f"AI prompt file is empty: {self.prompt_path}")
        return prompt

    @staticmethod
    def _card_text(card: Any) -> str:
        acpc = getattr(card, "acpc", None)
        if callable(acpc):
            try:
                return str(acpc())
            except Exception:
                pass
        return str(card)

    @staticmethod
    def _pot_odds(
        call: Optional[float], pot: Optional[float], big_blind: Optional[float]
    ) -> Optional[float]:
        if call is None or call <= 0:
            return None
        if pot is not None and pot > 0:
            pot_est = float(pot)
        elif big_blind is not None and big_blind > 0:
            pot_est = max(float(call) * 2.0 + 2.0 * float(big_blind), float(call) * 2.0)
        else:
            pot_est = float(call) * 2.0
        return float(call) / (pot_est + float(call))

    def _build_state(
        self,
        *,
        hero: Sequence[Any],
        board: Sequence[Any],
        opponents: int,
        call_amount: Optional[float],
        pot: Optional[float],
        can_raise: bool,
        raise_is_allin: bool,
        after_ratio: Optional[float],
        position: Optional[str],
        effective_stack: Optional[float],
        my_stack: Optional[float],
        live_players: Optional[int],
        table: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        opponents = max(1, min(5, int(opponents)))
        table = table or {}
        call = float(call_amount) if call_amount is not None else 0.0
        pot_val = float(pot) if pot is not None and pot > 0 else None
        big_blind_raw = table.get("big_blind")
        big_blind = float(big_blind_raw) if big_blind_raw is not None else None
        pot_odds = self._pot_odds(call, pot_val, big_blind)
        share = 1.0 / (opponents + 1)
        board_cards = [self._card_text(c) for c in board]
        street = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}.get(
            len(board_cards), "unknown"
        )
        available = table.get("available_actions")
        if not available:
            available = ["fold"]
            if call_amount is not None:
                available.append("check" if call <= 0 else "call")
            if can_raise:
                available.append("raise")
        allowed_presets = table.get("allowed_presets") or list(PRESETS)
        spr = None
        if effective_stack is not None and pot_val is not None and pot_val > 0:
            spr = float(effective_stack) / pot_val

        state: Dict[str, Any] = {
            "hand_number": table.get("hand_number"),
            "hero": {
                "cards": [self._card_text(c) for c in hero],
                "position": position,
            },
            "board": board_cards,
            "street": street,
            "pot": pot_val,
            "call_amount": call if call_amount is not None else None,
            "pot_odds": pot_odds,
            "share": share,
            "opponents": opponents,
            "live_players": int(live_players) if live_players is not None else None,
            "can_raise": bool(can_raise),
            "raise_is_allin": bool(raise_is_allin),
            "available_actions": list(available),
            "allowed_presets": list(allowed_presets),
            "after_ratio": float(after_ratio) if after_ratio is not None else None,
            "effective_stack": float(effective_stack) if effective_stack is not None else None,
            "my_stack": float(my_stack) if my_stack is not None else None,
            "spr": spr,
            "big_blind": big_blind,
            "players": table.get("players") or [],
            "dealer": table.get("dealer_seat"),
            "call_kind": table.get("call_kind"),
            "call_is_allin": table.get("call_is_allin"),
        }
        return state

    # --------------------------------------------------------------- HTTP client
    def _call_api(self, system_prompt: str, state: Dict[str, Any]) -> str:
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": "STATE:\n"
                + json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n\nReturn only the JSON object now.",
            },
        ]
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": False,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=data,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "sohoo/0.2",
            },
            method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            raise AIDecisionError(f"HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            raise AIDecisionError(f"request failed after {time.monotonic() - started:.2f}s: {exc}") from exc
        elapsed = time.monotonic() - started
        try:
            response_obj = json.loads(raw)
        except ValueError as exc:
            raise AIDecisionError(f"API returned non-JSON response (limit 200): {raw[:200]!r}") from exc
        if not isinstance(response_obj, dict):
            raise AIDecisionError("API response is not a JSON object")
        if response_obj.get("error"):
            raise AIDecisionError(f"API error: {str(response_obj['error'])[:400]}")
        choices = response_obj.get("choices") or []
        if not choices:
            raise AIDecisionError("API response has no choices")
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            finish = choice.get("finish_reason")
            raise AIDecisionError(f"API response has empty content (finish_reason={finish})")
        usage = response_obj.get("usage")
        LOG.debug(
            "AI response in %.2fs%s", elapsed, f" usage={usage}" if usage else ""
        )
        return content

    # --------------------------------------------------------------- parse/validate
    @staticmethod
    def _extract_json(content: str) -> Dict[str, Any]:
        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].strip().startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        start = text.find("{")
        if start < 0:
            raise AIDecisionError("AI response did not contain a JSON object")
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError as exc:
            raise AIDecisionError(f"AI response JSON could not be parsed: {exc}") from exc
        if not isinstance(obj, dict):
            raise AIDecisionError("AI decision is not a JSON object")
        return obj

    @staticmethod
    def _normalize_action(value: Any) -> str:
        text = str(value or "").strip().lower()
        aliases = {
            "fold": "fold",
            "check_call": "check_call",
            "checkcall": "check_call",
            "check-call": "check_call",
            "check/call": "check_call",
            "check": "check_call",
            "call": "check_call",
            "raise": "raise",
            "bet": "raise",
        }
        action = aliases.get(text)
        if action is None:
            raise AIDecisionError(f"AI returned invalid action: {value!r}")
        return action

    @staticmethod
    def _normalize_preset(value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        aliases = {
            "1/2底池": "1/2底池",
            "半池": "1/2底池",
            "1/2 pot": "1/2底池",
            "half pot": "1/2底池",
            "half-pot": "1/2底池",
            "halfpot": "1/2底池",
            "全底池": "全底池",
            "底池": "全底池",
            "pot": "全底池",
            "full pot": "全底池",
            "pot-sized": "全底池",
            "pot sized": "全底池",
            "2倍底池": "2倍底池",
            "2x pot": "2倍底池",
            "2x底池": "2倍底池",
            "double pot": "2倍底池",
            "ALL IN": "ALL IN",
            "ALLIN": "ALL IN",
            "all in": "ALL IN",
            "all-in": "ALL IN",
            "allin": "ALL IN",
            "全下": "ALL IN",
            "全押": "ALL IN",
        }
        normalized = aliases.get(text) or aliases.get(text.lower())
        if normalized not in PRESETS:
            raise AIDecisionError(f"AI returned invalid raise preset: {value!r}")
        return normalized

    @staticmethod
    def _probability(value: Any) -> Optional[float]:
        if isinstance(value, bool):
            return None
        try:
            if isinstance(value, str):
                text = value.strip()
                if text.endswith("%"):
                    number = float(text[:-1]) / 100.0
                else:
                    number = float(text)
            else:
                number = float(value)
        except (TypeError, ValueError):
            return None
        if 1.0 < number <= 100.0:
            number /= 100.0
        if 0.0 <= number <= 1.0:
            return number
        return None

    def _fallback_equity(
        self, hero: Sequence[Any], board: Sequence[Any], opponents: int
    ) -> Optional[float]:
        equity_fn = getattr(self.fallback, "equity", None)
        if not callable(equity_fn):
            return None
        try:
            return float(equity_fn(hero, board, opponents))
        except Exception:
            return None

    def _parse_decision(
        self,
        content: str,
        state: Dict[str, Any],
        hero: Optional[Sequence[Any]] = None,
        board: Optional[Sequence[Any]] = None,
    ) -> Decision:
        obj = self._extract_json(content)
        action = self._normalize_action(obj.get("action"))
        can_raise = bool(state.get("can_raise"))
        preset = None
        if action == "raise":
            preset = self._normalize_preset(obj.get("preset"))
            if preset is None:
                raise AIDecisionError("AI chose raise without a preset")
            if not can_raise:
                raise AIDecisionError("AI chose raise while can_raise is false")
        equity = self._probability(obj.get("equity"))
        if equity is None:
            equity = self._fallback_equity(
                hero, board, int(state.get("opponents") or 1)
            )
        if equity is None:
            equity = 0.0
        reason_raw = obj.get("reason")
        reason = str(reason_raw).strip() if reason_raw is not None else ""
        reason = " ".join(reason.split()) or "AI GTO decision"
        if len(reason) > 600:
            reason = reason[:597] + "..."
        return Decision(
            action=action,
            preset=preset,
            equity=float(equity),
            share=float(state.get("share") or 0.0),
            pot_odds=state.get("pot_odds"),
            reason=reason,
            opponents=int(state.get("opponents") or 1),
        )

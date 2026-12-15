"""OpenSpiel-backed decision engine.

Equity is computed by constructing a real No-Limit Hold'em game through
OpenSpiel's ``universal_poker`` implementation, fixing the hero's known cards
and the known board, sampling the unknown cards, and playing the hand to a
forced check/call showdown.  OpenSpiel's own showdown evaluator decides the
winners, so the engine is the actual decision core rather than a toy evaluator.
"""
from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

try:
    import pyspiel
except Exception as exc:  # pragma: no cover
    raise RuntimeError(
        "OpenSpiel is required (pip install open_spiel): %s" % (exc,)
    ) from exc

from .cards import Card


@dataclass
class Decision:
    action: str  # fold | check_call | raise
    preset: Optional[str]  # 1/2底池 | 全底池 | 2倍底池 | ALL IN
    equity: float
    share: float
    pot_odds: Optional[float]
    reason: str
    opponents: int


AGGRESSION_PROFILES = {
    # call_factor multiplies the pot-odds requirement: <1 = looser calls
    "tight": {"call_factor": 1.00, "bet_margin": 0.10, "raise_margin": 0.20, "allin_margin": 0.30},
    "normal": {"call_factor": 0.70, "bet_margin": 0.05, "raise_margin": 0.12, "allin_margin": 0.22},
    "loose": {"call_factor": 0.58, "bet_margin": 0.02, "raise_margin": 0.07, "allin_margin": 0.15},
}


class OpenSpielAdvisor:
    def __init__(
        self,
        big_blind: int,
        samples: int = 420,
        sample_budget: float = 0.8,
        aggression: str = "normal",
    ):
        if aggression not in AGGRESSION_PROFILES:
            raise ValueError(f"unknown aggression: {aggression}")
        self.big_blind = float(big_blind)
        self.samples = int(samples)
        self.sample_budget = float(sample_budget)
        self.aggression = aggression
        self.profile = AGGRESSION_PROFILES[aggression]
        self._games: Dict[int, object] = {}
        self._cache: Dict[str, float] = {}

    # ------------------------------------------------------------------ games
    def _game(self, opponents: int):
        nplayers = max(2, min(6, opponents + 1))
        game = self._games.get(nplayers)
        if game is not None:
            return game
        params = {
            "numPlayers": nplayers,
            "numRounds": 4,
            "blind": "1 2" + " 0" * (nplayers - 2),
            "betting": "nolimit",
            "stack": " ".join(["1000000"] * nplayers),
            "numSuits": 4,
            "numRanks": 13,
            "numHoleCards": 2,
            "numBoardCards": "0 3 1 1",
        }
        game = pyspiel.load_game("universal_poker", params)
        self._games[nplayers] = game
        return game

    @staticmethod
    def _deal_map(state):
        return {
            state.action_to_string(a).split("Deal ")[-1]: a
            for a in state.legal_actions()
        }

    def _showdown_share(self, game, sequence: Sequence[str], nplayers: int) -> float:
        """Return hero's share of the pot (1, 0.5, 0, ...) for one card sample."""
        state = game.new_initial_state()
        idx = 0
        guard = 0
        while not state.is_terminal() and guard < 120:
            guard += 1
            if state.is_chance_node():
                actions = self._deal_map(state)
                state.apply_action(actions[sequence[idx]])
                idx += 1
            else:
                legal = state.legal_actions()
                chosen = None
                for a in legal:
                    t = state.action_to_string(a).lower()
                    if "call" in t or "check" in t:
                        chosen = a
                        break
                if chosen is None:
                    chosen = legal[0]
                state.apply_action(chosen)
        if not state.is_terminal():
            return 0.0
        returns = list(state.returns())
        hero = returns[0]
        best = max(returns)
        if hero < best - 1e-9:
            return 0.0
        # hero is among the winners
        winners = sum(1 for r in returns if abs(r - best) < 1e-9)
        return 1.0 / max(1, winners)

    def equity(
        self,
        hero: Sequence[Card],
        board: Sequence[Card],
        opponents: int,
        samples: Optional[int] = None,
        time_budget: Optional[float] = None,
    ) -> float:
        if len(hero) != 2:
            return 0.0
        opponents = max(1, min(5, int(opponents)))
        board = list(board)
        if len(board) not in (0, 3, 4, 5):
            # a partial flop is treated as preflop
            board = []
        hero_cards = [c.acpc() for c in hero]
        board_cards = [c.acpc() for c in board]
        if len(set(hero_cards + board_cards)) != len(hero_cards) + len(board_cards):
            return 0.0
        key = "|".join(
            [",".join(sorted(hero_cards)), ",".join(sorted(board_cards)), str(opponents)]
        )
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        nplayers = opponents + 1
        game = self._game(opponents)
        full_deck = [r + s for r in "23456789TJQKA" for s in "cdhs"]
        remaining = [c for c in full_deck if c not in hero_cards and c not in board_cards]
        need_board = 5 - len(board_cards)
        samples = self.samples if samples is None else int(samples)
        budget = self.sample_budget if time_budget is None else float(time_budget)
        seed = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big")
        rng = random.Random(seed)
        total = 0.0
        done = 0
        t0 = time.monotonic()
        while done < samples:
            if done >= 20 and time.monotonic() - t0 > budget:
                break
            deck = remaining[:]
            rng.shuffle(deck)
            pos = 0
            hole = []
            for _ in range(opponents):
                hole.append([deck[pos], deck[pos + 1]])
                pos += 2
            extra_board = deck[pos : pos + need_board]
            sequence = hero_cards + [c for pair in hole for c in pair] + board_cards + extra_board
            total += self._showdown_share(game, sequence, nplayers)
            done += 1
        value = total / max(1, done)
        if len(self._cache) < 512:
            self._cache[key] = value
        return value

    # --------------------------------------------------------------- decision
    def decide(
        self,
        hero: Sequence[Card],
        board: Sequence[Card],
        opponents: int,
        call_amount: Optional[float],
        pot: Optional[float] = None,
        can_raise: bool = True,
        raise_is_allin: bool = False,
        after_ratio: Optional[float] = None,
        position: Optional[str] = None,
        effective_stack: Optional[float] = None,
        my_stack: Optional[float] = None,
        live_players: Optional[int] = None,
    ) -> Decision:
        opponents = max(1, min(5, int(opponents)))
        equity = self.equity(hero, board, opponents)
        share = 1.0 / (opponents + 1)
        call = float(call_amount or 0.0)
        # Position: late_adv = +1 for last to act, -1 for first to act.
        if after_ratio is None:
            late_adv = 0.0
        else:
            late_adv = 1.0 - 2.0 * float(after_ratio)
        pos_adj = -0.015 * late_adv
        pot_est = float(pot) if pot and pot > 0 else max(call * 2.0 + 2.0 * self.big_blind, call * 2.0)
        spr = None
        if effective_stack is not None and pot_est > 0:
            spr = float(effective_stack) / pot_est
        spr_adj = 0.0
        if spr is not None:
            if spr > 4.0:
                spr_adj = -0.010  # deep stacks: implied odds, call a bit wider
            elif spr < 1.5:
                spr_adj = 0.010   # committing: demand slightly more equity
        prof = self.profile
        ctx = f"pos={position or '?'} after_ratio={('%.2f' % after_ratio) if after_ratio is not None else '?'} " \
              f"pot={pot_est:.0f} spr={('%.2f' % spr) if spr is not None else '?'} " \
              f"eff_stack={('%.0f' % effective_stack) if effective_stack is not None else '?'} " \
              f"players={live_players if live_players is not None else '?'} style={self.aggression}"

        if call <= 0:
            # No bet to call: check or value bet.
            threshold = share + prof["bet_margin"] + pos_adj
            if can_raise and equity > threshold:
                if raise_is_allin and equity <= share + prof["allin_margin"]:
                    return Decision("check_call", None, equity, share, None, f"check (raise would be all-in) {ctx}", opponents)
                preset, note = self._preset(equity, share, spr, pot=pot_est, call=call, my_stack=my_stack)
                return Decision("raise", preset, equity, share, None, f"value bet: equity {equity:.3f} > {threshold:.3f} {ctx} {note}".strip(), opponents)
            return Decision("check_call", None, equity, share, None, f"check {ctx}", opponents)

        pot_odds = call / (pot_est + call)
        required = pot_odds * prof["call_factor"] + pos_adj + spr_adj
        if equity + 1e-9 < required:
            return Decision("fold", None, equity, share, pot_odds, f"fold: equity {equity:.3f} < required {required:.3f} {ctx}", opponents)
        raise_threshold = share + prof["raise_margin"] + pos_adj
        if can_raise and equity > raise_threshold:
            if raise_is_allin and equity <= share + prof["allin_margin"]:
                return Decision("check_call", None, equity, share, pot_odds, f"call (raise would be all-in) {ctx}", opponents)
            preset, note = self._preset(equity, share, spr, pot=pot_est, call=call, my_stack=my_stack)
            return Decision("raise", preset, equity, share, pot_odds, f"raise: equity {equity:.3f} > {raise_threshold:.3f} {ctx} {note}".strip(), opponents)
        return Decision("check_call", None, equity, share, pot_odds, f"call: equity {equity:.3f} >= required {required:.3f} {ctx}", opponents)

    @staticmethod
    def _preset(
        equity: float,
        share: float,
        spr: Optional[float] = None,
        pot: Optional[float] = None,
        call: float = 0.0,
        my_stack: Optional[float] = None,
    ):
        if equity > share + 0.35:
            base = "2倍底池"
        elif equity > share + 0.25:
            base = "全底池"
        else:
            base = "1/2底池"
        order = ["1/2底池", "全底池", "2倍底池"]
        if spr is not None and spr < 1.0:
            if base in order:
                base = order[min(len(order) - 1, order.index(base) + 1)]
        elif spr is not None and spr > 8.0:
            if base in order:
                base = order[max(0, order.index(base) - 1)]
        note = ""
        if pot and pot > 0 and my_stack is not None:
            available = max(0.0, float(my_stack) - max(float(call), 0.0))
            fraction = {"1/2底池": 0.5, "全底池": 1.0, "2倍底池": 2.0}
            wanted = base
            chosen = None
            if wanted in order:
                # step down towards smaller sizes, never past the desired size
                for opt in reversed(order[: order.index(wanted) + 1]):
                    if fraction[opt] * pot <= available + 1e-9:
                        chosen = opt
                        break
            else:
                chosen = wanted
            if chosen is None:
                chosen = "ALL IN"
            if chosen != wanted:
                note = (
                    f"stack cap {wanted}->{chosen} "
                    f"(stack {my_stack:.0f}, pot {pot:.0f}, call {call:.0f})"
                )
            base = chosen
        return base, note

#!/usr/bin/env python3
"""Generate the 52 small SVG playing-card images used by the web console.

Run from the repository root:

    python3 scripts/generate_card_svgs.py

The cards are intentionally simple vector faces so the history table stays
readable at small sizes and the project needs no external image package.
"""
from __future__ import annotations

import os

RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
SUITS = {"c": "♣", "d": "♦", "h": "♥", "s": "♠"}
RED = {"d", "h"}
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sohoo", "webui", "cards")


def svg_card(rank: str, suit: str) -> str:
    code = ("T" if rank == "10" else rank) + suit
    symbol = SUITS[suit]
    color = "#c92a3f" if suit in RED else "#241f35"
    rank_size = 24 if rank == "10" else 30
    alt = rank + symbol
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="120" height="168" viewBox="0 0 120 168" role="img" aria-label="{alt}">
  <rect x="1.5" y="1.5" width="117" height="165" rx="10" fill="#fffdf8" stroke="#c9c3dc" stroke-width="2"/>
  <rect x="7" y="7" width="106" height="154" rx="6" fill="none" stroke="#ece7f8" stroke-width="1"/>
  <g fill="{color}" font-family="Arial, Helvetica, sans-serif" font-weight="700" text-anchor="middle">
    <text x="27" y="38" font-size="{rank_size}">{rank}</text>
    <text x="27" y="59" font-size="21">{symbol}</text>
    <text x="60" y="108" font-size="58">{symbol}</text>
  </g>
  <g transform="rotate(180 60 84)" fill="{color}" font-family="Arial, Helvetica, sans-serif" font-weight="700" text-anchor="middle">
    <text x="27" y="38" font-size="{rank_size}">{rank}</text>
    <text x="27" y="59" font-size="21">{symbol}</text>
  </g>
</svg>
'''


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    for rank in RANKS:
        for suit in SUITS:
            code = ("T" if rank == "10" else rank) + suit
            path = os.path.join(OUT_DIR, code + ".svg")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(svg_card(rank, suit))
    print(f"wrote {len(RANKS) * len(SUITS)} cards to {OUT_DIR}")


if __name__ == "__main__":
    main()

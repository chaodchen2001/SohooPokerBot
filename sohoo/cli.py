"""Command line entry point.

Usage:
    sohoo -l 20k -h 10

``-l`` is the big blind of the desired table level (for example ``60k`` is
the 30K/60K level, ``20k`` is the 10K/20K level).  ``-h`` is the number of
hands to play.  The short -h flag intentionally means "hands" rather than
argparse's default "help"; use ``--help`` for help.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from .bot import Bot
from .ocr import parse_amount_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sohoo",
        add_help=False,
        description="Automated stability test for 竞技联盟德州扑克 via iPhone Mirroring.",
    )
    parser.add_argument("-l", "--level", required=True, help="table level, e.g. 20k (big blind) or 30k/60k")
    parser.add_argument("-h", "--hands", required=True, type=int, help="number of hands to play")
    parser.add_argument("--help", action="help", help="show this help message and exit")
    parser.add_argument("--debug", action="store_true", help="save frames around state changes and decisions")
    parser.add_argument("--dry-run", action="store_true", help="do not send clicks (read-only reconnaissance)")
    parser.add_argument("--no-social", action="store_true", help="disable random chat / emote actions")
    parser.add_argument("--no-entropy", action="store_true", help="disable harmless idle clicks")
    parser.add_argument("--seed", type=int, default=None, help="RNG seed for reproducible random choices")
    parser.add_argument("--max-minutes", type=float, default=30.0, help="global watchdog (default: 30)")
    parser.add_argument(
        "-a",
        "--aggression",
        choices=["tight", "normal", "loose"],
        default="normal",
        help="strategy tightness: tight=保守, normal=正常, loose=激进 (default: normal)",
    )
    return parser


def parse_level_bb(value: str) -> int:
    text = value.strip().replace(" ", "")
    if "/" in text:
        text = text.split("/")[-1]  # accept 30k/60k shorthand; the big blind is the level
    amount = parse_amount_text(text)
    if amount is None or amount <= 0:
        raise ValueError(f"invalid level: {value!r}")
    return int(round(amount))


def setup_logging(debug: bool = False) -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    log_dir = os.path.join(os.getcwd(), "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, f"sohoo_{stamp}.log")
    LOG = logging.getLogger("sohoo")
    LOG.setLevel(logging.DEBUG)
    LOG.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s")
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(fmt)
    LOG.addHandler(fh)
    LOG.addHandler(sh)
    LOG.propagate = False
    return log_path


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.hands <= 0:
        print("error: -h/--hands must be positive", file=sys.stderr)
        return 2
    try:
        level_bb = parse_level_bb(args.level)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    log_path = setup_logging(args.debug)
    LOG = logging.getLogger("sohoo")
    LOG.info("log file: %s", log_path)
    debug_dir = None
    if args.debug:
        debug_dir = os.path.join(os.getcwd(), "logs", "debug_" + time.strftime("%Y%m%d_%H%M%S"))
    bot = Bot(
        level_bb=level_bb,
        hands=args.hands,
        dry_run=args.dry_run,
        debug=args.debug,
        debug_dir=debug_dir,
        social=not args.no_social,
        entropy=not args.no_entropy,
        seed=args.seed,
        max_minutes=args.max_minutes,
        aggression=args.aggression,
    )
    ok = False
    try:
        ok = bot.run()
    except Exception:
        LOG.exception("fatal error")
        ok = False
    LOG.info("exit: %s", "success" if ok else "failure")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

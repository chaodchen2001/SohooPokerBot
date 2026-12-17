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

from .ai_advisor import AIDecisionError, DEFAULT_PROMPT_PATH
from .bot import Bot
from .config import resolve_ai_config
from .db import SohoDB, default_db_path
from .ocr import parse_amount_text
from .providers import PROVIDERS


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
        "--db",
        default=None,
        help="SQLite database path (default: ./data/sohoo.db)",
    )
    parser.add_argument(
        "--decision",
        choices=["ai"],
        default="ai",
        help="decision backend (AI only; OpenSpiel was removed in v0.3; flag kept for compatibility)",
    )
    parser.add_argument(
        "--ai-provider",
        choices=sorted(PROVIDERS),
        default=None,
        help="LLM provider (default: value saved in web settings, else deepseek)",
    )
    parser.add_argument(
        "--ai-model",
        default=None,
        help="AI model name (default: value saved in web settings, else provider default)",
    )
    parser.add_argument(
        "--ai-base-url",
        default=None,
        help="OpenAI-compatible API base URL (default: provider default or saved settings)",
    )
    parser.add_argument(
        "--ai-api-key-env",
        default=None,
        help="environment variable holding the API key (fallback when no key is saved)",
    )
    parser.add_argument(
        "--ai-prompt",
        default=None,
        help=f"editable AI system prompt file (default: {DEFAULT_PROMPT_PATH})",
    )
    parser.add_argument(
        "--ai-timeout",
        type=float,
        default=None,
        help="AI HTTP timeout in seconds (default: saved settings or 4.5)",
    )
    parser.add_argument(
        "--ai-temperature",
        type=float,
        default=0.2,
        help="AI sampling temperature (default: 0.2)",
    )
    parser.add_argument(
        "--ai-max-tokens",
        type=int,
        default=None,
        help="AI maximum output tokens (default: saved settings or 128)",
    )
    parser.add_argument(
        "--ai-cache-seconds",
        type=float,
        default=8.0,
        help="reuse an identical AI state for this many seconds (0 disables; default: 8)",
    )
    return parser


def build_web_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sohoo web",
        description="Launch the local data dashboard and settings console.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="port (default: 8765)")
    parser.add_argument("--db", default=None, help="SQLite database path (default: ./data/sohoo.db)")
    parser.add_argument(
        "--logs-dir",
        default=None,
        help="log directory for the live log window (default: ./logs)",
    )
    return parser


def build_migrate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sohoo migrate",
        description="Import old history CSV/Markdown files into SQLite.",
    )
    parser.add_argument("--db", default=None, help="SQLite database path (default: ./data/sohoo.db)")
    parser.add_argument("--logs-dir", default=None, help="legacy history directory (default: ./logs)")
    parser.add_argument(
        "--delete",
        action="store_true",
        help="delete legacy history CSV/Markdown files after a successful migration",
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
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "web":
        from .web import run_web

        args = build_web_parser().parse_args(raw_argv[1:])
        return run_web(
            host=args.host,
            port=args.port,
            db_path=args.db or default_db_path(),
            logs_dir=args.logs_dir,
        )
    if raw_argv and raw_argv[0] == "migrate":
        args = build_migrate_parser().parse_args(raw_argv[1:])
        logs_dir = args.logs_dir or os.path.join(os.getcwd(), "logs")
        with SohoDB(args.db or default_db_path()) as db:
            summary = db.migrate_legacy(logs_dir)
            deleted = db.delete_legacy_files(logs_dir) if args.delete else []
        print(
            "migrated "
            f"{summary['sessions']} sessions, {summary['hands']} hands, {summary['actions']} actions; "
            f"skipped={summary['skipped_sessions']}; deleted={len(deleted)} legacy files"
        )
        if summary["skipped_sessions"]:
            print("note: some legacy sessions already existed in the database and were skipped")
        return 0

    parser = build_parser()
    args = parser.parse_args(raw_argv)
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
    if args.ai_timeout is not None and args.ai_timeout <= 0:
        print("error: --ai-timeout must be positive", file=sys.stderr)
        return 2
    if args.ai_max_tokens is not None and args.ai_max_tokens <= 0:
        print("error: --ai-max-tokens must be positive", file=sys.stderr)
        return 2
    if args.ai_cache_seconds < 0:
        print("error: --ai-cache-seconds must be non-negative", file=sys.stderr)
        return 2
    prompt_path = args.ai_prompt or DEFAULT_PROMPT_PATH
    if not os.path.isfile(prompt_path):
        print(f"error: AI system prompt file not found: {prompt_path}", file=sys.stderr)
        return 2
    try:
        ai_config = resolve_ai_config(
            args.db,
            provider=args.ai_provider,
            model=args.ai_model,
            base_url=args.ai_base_url,
            api_key_env=args.ai_api_key_env,
            timeout=args.ai_timeout,
            max_tokens=args.ai_max_tokens,
            prompt_path=prompt_path,
            temperature=args.ai_temperature,
            cache_seconds=args.ai_cache_seconds,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if ai_config.timeout <= 0:
        print("error: --ai-timeout must be positive", file=sys.stderr)
        return 2
    if ai_config.max_tokens <= 0:
        print("error: --ai-max-tokens must be positive", file=sys.stderr)
        return 2
    try:
        ai_config.api_key()
    except AIDecisionError:
        print(
            "error: AI decision requires an API key in the web settings database "
            f"or environment variable {ai_config.api_key_env}",
            file=sys.stderr,
        )
        return 2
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
        ai_config=ai_config,
        db_path=args.db,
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

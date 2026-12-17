"""SQLite persistence for hands, actions, AI decisions, and settings.

v0.4 replaces the old per-session CSV/Markdown history files with a single
local database.  The database is intentionally dependency-free (stdlib
``sqlite3``) so the bot and the lightweight web console can share it safely in
WAL mode.
"""
from __future__ import annotations

import csv
import glob
import os
import sqlite3
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_DB_DIR = "data"
DEFAULT_DB_NAME = "sohoo.db"
DEFAULT_PROVIDER = "deepseek"
DEFAULT_TIMEOUT = 4.5
DEFAULT_MAX_TOKENS = 128
BOT_STALE_SECONDS = 20.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL UNIQUE,
    label TEXT,
    started_at TEXT,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS hands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    session_hand INTEGER,
    started_at TEXT,
    ended_at TEXT,
    big_blind REAL,
    game_level TEXT,
    buy_in REAL,
    hero_position TEXT,
    hero_cards TEXT,
    board TEXT,
    hero_stack_start REAL,
    hero_stack_end REAL,
    hero_net REAL,
    cumulative_net REAL,
    hero_result TEXT,
    final_pot REAL,
    action_count INTEGER DEFAULT 0,
    positions_summary TEXT,
    migrated INTEGER DEFAULT 0,
    UNIQUE(session_id, session_hand)
);
CREATE INDEX IF NOT EXISTS idx_hands_started ON hands(started_at);
CREATE INDEX IF NOT EXISTS idx_hands_result ON hands(hero_result);
CREATE INDEX IF NOT EXISTS idx_hands_position ON hands(hero_position);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hand_id INTEGER NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    seq INTEGER,
    street TEXT,
    detected_at TEXT,
    seat TEXT,
    position TEXT,
    is_hero INTEGER DEFAULT 0,
    action TEXT,
    raw_action TEXT,
    amount REAL,
    stack_after REAL,
    pot_after REAL,
    board TEXT,
    hero_cards TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_hand ON actions(hand_id, seq);

CREATE TABLE IF NOT EXISTS ai_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hand_id INTEGER NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    created_at TEXT,
    street TEXT,
    position TEXT,
    action TEXT,
    preset TEXT,
    reason TEXT,
    call_amount REAL,
    pot REAL,
    pot_odds REAL,
    opponents INTEGER,
    provider TEXT,
    model TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens INTEGER DEFAULT 0,
    cost_cny REAL,
    cached INTEGER DEFAULT 0,
    fallback INTEGER DEFAULT 0,
    action_ev REAL
);
CREATE INDEX IF NOT EXISTS idx_decisions_hand ON ai_decisions(hand_id);
CREATE INDEX IF NOT EXISTS idx_decisions_created ON ai_decisions(created_at);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS legacy_migrations (
    source TEXT PRIMARY KEY,
    migrated_at TEXT,
    hands INTEGER DEFAULT 0,
    actions INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bot_runtime (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL,
    pid INTEGER,
    started_at TEXT,
    heartbeat_at TEXT,
    ended_at TEXT,
    level_bb INTEGER,
    goal_hands INTEGER,
    hands_played INTEGER DEFAULT 0,
    error TEXT
);
"""


def default_db_path() -> str:
    return os.path.join(os.getcwd(), DEFAULT_DB_DIR, DEFAULT_DB_NAME)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _float_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"?", "None", "null"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _int_or_none(value: Any) -> Optional[int]:
    number = _float_or_none(value)
    return int(number) if number is not None else None


def _str(value: Any) -> str:
    return "" if value is None else str(value)


def _format_blind(value: float) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:g}m"
    if value >= 1_000:
        return f"{value / 1_000:g}k"
    return f"{value:g}"


def format_game_level(big_blind: Any) -> str:
    """Derive the game level label (small blind / big blind) from big blind.

    Examples: 20000 -> ``10k/20k``, 120000 -> ``60k/120k``.
    """
    amount = _float_or_none(big_blind)
    if amount is None or amount <= 0:
        return ""
    return f"{_format_blind(amount / 2)}/{_format_blind(amount)}"


class SohoDB:
    """Thin SQLite wrapper used by the recorder, web console and migration."""

    def __init__(self, path: Optional[str] = None):
        self.path = os.path.abspath(path or default_db_path())
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
        self.conn = sqlite3.connect(self.path, timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._ensure_game_level_column()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def __enter__(self) -> "SohoDB":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def _ensure_game_level_column(self) -> None:
        """Upgrade pre-v0.4.2 databases and backfill derived game levels."""
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(hands)")}
        if "game_level" not in columns:
            self.conn.execute("ALTER TABLE hands ADD COLUMN game_level TEXT")
            self.conn.commit()
        unknown = self.conn.execute(
            "SELECT id, big_blind FROM hands WHERE game_level IS NULL OR game_level=''"
        ).fetchall()
        if unknown:
            updates = [
                (format_game_level(row["big_blind"]), int(row["id"]))
                for row in unknown
                if format_game_level(row["big_blind"])
            ]
            if updates:
                self.conn.executemany("UPDATE hands SET game_level=? WHERE id=?", updates)
                self.conn.commit()

    # ------------------------------------------------------------------ settings
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        return row["value"]

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, None if value is None else str(value), _now_iso()),
        )
        self.conn.commit()

    def get_ai_settings(self) -> Dict[str, Any]:
        from .providers import PROVIDERS

        provider = str(self.get_setting("provider", DEFAULT_PROVIDER) or DEFAULT_PROVIDER)
        if provider not in PROVIDERS:
            provider = DEFAULT_PROVIDER
        models = {
            pid: str(self.get_setting(f"model_{pid}", spec.default_model) or spec.default_model)
            for pid, spec in PROVIDERS.items()
        }
        api_keys = {
            pid: str(self.get_setting(f"api_key_{pid}", "") or "")
            for pid in PROVIDERS
        }
        return {
            "provider": provider,
            "models": models,
            "api_keys": api_keys,
            "timeout": float(self.get_setting("timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT),
            "max_tokens": int(self.get_setting("max_tokens", DEFAULT_MAX_TOKENS) or DEFAULT_MAX_TOKENS),
            "thinking": str(self.get_setting("thinking", "0")).lower() in {"1", "true", "yes", "on"},
        }

    # --------------------------------------------------------------- bot status
    def mark_bot_running(
        self,
        pid: int,
        *,
        level_bb: Optional[int] = None,
        goal_hands: Optional[int] = None,
        hands_played: int = 0,
        started_at: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        self.conn.execute(
            "INSERT INTO bot_runtime(id, state, pid, started_at, heartbeat_at, ended_at, "
            "level_bb, goal_hands, hands_played, error) VALUES(1,'running',?,?,?,NULL,?,?,?,NULL) "
            "ON CONFLICT(id) DO UPDATE SET state='running', pid=excluded.pid, "
            "started_at=excluded.started_at, heartbeat_at=excluded.heartbeat_at, ended_at=NULL, "
            "level_bb=excluded.level_bb, goal_hands=excluded.goal_hands, "
            "hands_played=excluded.hands_played, error=NULL",
            (int(pid), started_at or now, now, level_bb, goal_hands, int(hands_played)),
        )
        self.conn.commit()

    def heartbeat_bot(self, hands_played: int = 0) -> None:
        self.conn.execute(
            "UPDATE bot_runtime SET state='running', heartbeat_at=?, hands_played=? WHERE id=1",
            (_now_iso(), int(hands_played)),
        )
        self.conn.commit()

    def mark_bot_stopped(
        self,
        *,
        hands_played: Optional[int] = None,
        error: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        row = self.conn.execute("SELECT hands_played FROM bot_runtime WHERE id=1").fetchone()
        hands = int(hands_played if hands_played is not None else (row["hands_played"] if row else 0) or 0)
        if row is None:
            self.conn.execute(
                "INSERT INTO bot_runtime(id, state, pid, started_at, heartbeat_at, ended_at, "
                "hands_played, error) VALUES(1,'stopped',NULL,NULL,?,?,?,?)",
                (now, now, hands, error),
            )
        else:
            self.conn.execute(
                "UPDATE bot_runtime SET state='stopped', ended_at=?, heartbeat_at=?, "
                "hands_played=?, error=? WHERE id=1",
                (now, now, hands, error),
            )
        self.conn.commit()

    def get_bot_status(self) -> Dict[str, Any]:
        row = self.conn.execute("SELECT * FROM bot_runtime WHERE id=1").fetchone()
        now = datetime.now().astimezone()
        if row is None:
            return {
                "state": "stopped",
                "running": False,
                "stale": False,
                "pid": None,
                "started_at": None,
                "heartbeat_at": None,
                "ended_at": None,
                "level_bb": None,
                "goal_hands": None,
                "hands_played": 0,
                "error": None,
                "heartbeat_age_seconds": None,
            }
        status = {key: row[key] for key in row.keys()}
        age = None
        heartbeat = status.get("heartbeat_at")
        if heartbeat:
            try:
                beat = datetime.fromisoformat(str(heartbeat))
                if beat.tzinfo is None:
                    beat = beat.astimezone()
                age = max(0.0, (now - beat).total_seconds())
            except ValueError:
                age = None
        running = status.get("state") == "running" and age is not None and age <= BOT_STALE_SECONDS
        status["running"] = bool(running)
        status["stale"] = bool(status.get("state") == "running" and not running)
        status["heartbeat_age_seconds"] = round(age, 1) if age is not None else None
        return status

    # ------------------------------------------------------------------ sessions
    def ensure_session(self, source: str, started_at: Optional[str] = None, label: Optional[str] = None) -> int:
        row = self.conn.execute("SELECT id FROM sessions WHERE source=?", (source,)).fetchone()
        if row is not None:
            return int(row["id"])
        cur = self.conn.execute(
            "INSERT INTO sessions(source, label, started_at) VALUES(?,?,?)",
            (source, label, started_at or _now_iso()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_session(self, session_id: int, ended_at: Optional[str] = None, label: Optional[str] = None) -> None:
        if ended_at is None and label is None:
            return
        clauses = []
        values: List[Any] = []
        if ended_at is not None:
            clauses.append("ended_at=?")
            values.append(ended_at)
        if label is not None:
            clauses.append("label=?")
            values.append(label)
        values.append(session_id)
        self.conn.execute(f"UPDATE sessions SET {', '.join(clauses)} WHERE id=?", values)
        self.conn.commit()

    # --------------------------------------------------------------------- hands
    def create_hand(
        self,
        session_id: int,
        session_hand: int,
        started_at: str,
        big_blind: Optional[float],
        buy_in: Optional[float],
        hero_cards: str,
        hero_position: Optional[str] = None,
        positions_summary: str = "",
        migrated: int = 0,
        game_level: Optional[str] = None,
    ) -> int:
        level = game_level or format_game_level(big_blind)
        cur = self.conn.execute(
            "INSERT INTO hands(session_id, session_hand, started_at, big_blind, game_level, "
            "buy_in, hero_cards, hero_position, positions_summary, migrated) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                int(session_hand),
                started_at,
                big_blind,
                level,
                buy_in,
                hero_cards,
                hero_position,
                positions_summary,
                1 if migrated else 0,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_hand(
        self,
        hand_id: int,
        *,
        ended_at: str,
        board: str,
        hero_position: Optional[str],
        hero_stack_start: Optional[float],
        hero_stack_end: Optional[float],
        hero_net: Optional[float],
        cumulative_net: Optional[float],
        hero_result: str,
        final_pot: Optional[float],
        action_count: int,
        positions_summary: str,
        actions: Sequence[Any],
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE hands SET ended_at=?, board=?, hero_position=?, hero_stack_start=?, "
                "hero_stack_end=?, hero_net=?, cumulative_net=?, hero_result=?, final_pot=?, "
                "action_count=?, positions_summary=? WHERE id=?",
                (
                    ended_at,
                    board,
                    hero_position,
                    hero_stack_start,
                    hero_stack_end,
                    hero_net,
                    cumulative_net,
                    hero_result,
                    final_pot,
                    int(action_count),
                    positions_summary,
                    hand_id,
                ),
            )
            if actions:
                self.conn.executemany(
                    "INSERT INTO actions(hand_id, seq, street, detected_at, seat, position, "
                    "is_hero, action, raw_action, amount, stack_after, pot_after, board, hero_cards) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            hand_id,
                            a.seq,
                            a.street,
                            a.detected_at,
                            a.seat,
                            a.position,
                            int(bool(a.is_hero)),
                            a.action,
                            a.raw_action,
                            a.amount,
                            a.stack_after,
                            a.pot_after,
                            a.board,
                            a.hero_cards,
                        )
                        for a in actions
                    ],
                )

    def record_decision(
        self,
        hand_id: int,
        decision: Any,
        *,
        street: Optional[str] = None,
        position: Optional[str] = None,
        opponents: Optional[int] = None,
        call_amount: Optional[float] = None,
        pot: Optional[float] = None,
        pot_odds: Optional[float] = None,
        created_at: Optional[str] = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO ai_decisions(hand_id, created_at, street, position, action, preset, "
            "reason, call_amount, pot, pot_odds, opponents, provider, model, prompt_tokens, "
            "completion_tokens, total_tokens, cost_cny, cached, fallback, action_ev) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                hand_id,
                created_at or _now_iso(),
                street,
                position,
                getattr(decision, "action", None),
                getattr(decision, "preset", None),
                getattr(decision, "reason", "") or "",
                call_amount,
                pot,
                pot_odds,
                opponents,
                getattr(decision, "provider", "") or None,
                getattr(decision, "model", "") or None,
                int(getattr(decision, "prompt_tokens", 0) or 0),
                int(getattr(decision, "completion_tokens", 0) or 0),
                int(getattr(decision, "total_tokens", 0) or 0),
                getattr(decision, "cost_cny", None),
                1 if getattr(decision, "cached", False) else 0,
                1 if getattr(decision, "fallback", False) else 0,
                None,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    # ------------------------------------------------------------------ queries
    @staticmethod
    def _hand_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {k: row[k] for k in row.keys()}

    def _session_map(self) -> Dict[int, str]:
        return {
            int(r["id"]): str(r["source"] or "")
            for r in self.conn.execute("SELECT id, source FROM sessions")
        }

    def _actions_by_hand(self, hand_ids: Sequence[int]) -> Dict[int, List[Dict[str, Any]]]:
        if not hand_ids:
            return {}
        placeholders = ",".join("?" for _ in hand_ids)
        rows = self.conn.execute(
            f"SELECT * FROM actions WHERE hand_id IN ({placeholders}) ORDER BY hand_id, seq, id",
            tuple(hand_ids),
        ).fetchall()
        grouped: Dict[int, List[Dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(int(row["hand_id"]), []).append({k: row[k] for k in row.keys()})
        return grouped

    @staticmethod
    def _format_action(action: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if action is None:
            return None
        return {
            "seat": action.get("seat"),
            "position": action.get("position"),
            "is_hero": bool(action.get("is_hero")),
            "action": action.get("action"),
            "raw_action": action.get("raw_action"),
            "street": action.get("street"),
        }

    def list_hands(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        result: Optional[str] = None,
        position: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        query: Optional[str] = None,
        session: Optional[str] = None,
    ) -> Dict[str, Any]:
        page = max(1, int(page or 1))
        page_size = max(1, min(20, int(page_size or 20)))
        where: List[str] = []
        params: List[Any] = []
        if result in {"win", "loss", "break-even"}:
            where.append("h.hero_result = ?")
            params.append(result)
        if position:
            where.append("h.hero_position = ?")
            params.append(position)
        if date_from:
            where.append("date(h.started_at) >= date(?)")
            params.append(date_from)
        if date_to:
            where.append("date(h.started_at) <= date(?)")
            params.append(date_to)
        if session:
            where.append("s.source = ?")
            params.append(session)
        if query:
            pattern = f"%{query.strip().lower()}%"
            where.append("(lower(coalesce(h.hero_cards,'')) LIKE ? OR lower(coalesce(h.board,'')) LIKE ?)")
            params.extend([pattern, pattern])
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(
            self.conn.execute(
                f"SELECT COUNT(*) FROM hands h JOIN sessions s ON s.id=h.session_id{where_sql}",
                tuple(params),
            ).fetchone()[0]
        )
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        offset = (page - 1) * page_size
        rows = self.conn.execute(
            f"SELECT h.*, s.source AS session_source FROM hands h JOIN sessions s ON s.id=h.session_id"
            f"{where_sql} ORDER BY h.started_at DESC, h.id DESC LIMIT ? OFFSET ?",
            tuple(params + [page_size, offset]),
        ).fetchall()
        hand_ids = [int(r["id"]) for r in rows]
        actions = self._actions_by_hand(hand_ids)
        decisions: Dict[int, Dict[str, Any]] = {}
        if hand_ids:
            placeholders = ",".join("?" for _ in hand_ids)
            for row in self.conn.execute(
                f"SELECT hand_id, COUNT(*) AS n, COALESCE(SUM(total_tokens),0) AS tokens, "
                f"COALESCE(SUM(cost_cny),0) AS cost FROM ai_decisions WHERE hand_id IN ({placeholders}) "
                "GROUP BY hand_id",
                tuple(hand_ids),
            ):
                decisions[int(row["hand_id"])] = {
                    "count": int(row["n"]),
                    "tokens": int(row["tokens"]),
                    "cost_cny": float(row["cost"] or 0.0),
                }
        items = []
        for row in rows:
            hand_id = int(row["id"])
            acts = actions.get(hand_id, [])
            hero_last = next((a for a in reversed(acts) if a.get("is_hero")), None)
            last = acts[-1] if acts else None
            item = self._hand_dict(row)
            item["id"] = hand_id
            item["session"] = row["session_source"]
            item["hero_last_action"] = self._format_action(hero_last)
            item["last_action"] = self._format_action(last)
            item["action_ev"] = None  # not available until an EV/solver layer exists
            item["ai_decision_count"] = decisions.get(hand_id, {}).get("count", 0)
            item["ai_tokens"] = decisions.get(hand_id, {}).get("tokens", 0)
            item["ai_cost_cny"] = decisions.get(hand_id, {}).get("cost_cny", 0.0)
            items.append(item)
        return {
            "items": items,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": page_size,
            "filters": {
                "result": result,
                "position": position,
                "date_from": date_from,
                "date_to": date_to,
                "query": query,
                "session": session,
            },
        }

    def get_hand(self, hand_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT h.*, s.source AS session_source FROM hands h JOIN sessions s ON s.id=h.session_id WHERE h.id=?",
            (int(hand_id),),
        ).fetchone()
        if row is None:
            return None
        item = self._hand_dict(row)
        item["session"] = row["session_source"]
        item["actions"] = self._actions_by_hand([int(hand_id)]).get(int(hand_id), [])
        hero_last = next((a for a in reversed(item["actions"]) if a.get("is_hero")), None)
        item["hero_last_action"] = self._format_action(hero_last)
        item["last_action"] = self._format_action(item["actions"][-1] if item["actions"] else None)
        item["action_ev"] = None
        decisions = [
            {k: r[k] for k in r.keys()}
            for r in self.conn.execute(
                "SELECT * FROM ai_decisions WHERE hand_id=? ORDER BY id", (int(hand_id),)
            )
        ]
        item["ai_decisions"] = decisions
        item["ai_decision_count"] = len(decisions)
        item["ai_tokens"] = sum(int(d.get("total_tokens") or 0) for d in decisions)
        item["ai_cost_cny"] = sum(float(d.get("cost_cny") or 0.0) for d in decisions)
        return item

    def hero_stats(self) -> Dict[str, Any]:
        totals = self.conn.execute("SELECT COUNT(*) AS n, SUM(CASE WHEN hero_result='win' THEN 1 ELSE 0 END) AS wins FROM hands").fetchone()
        n_hands = int(totals["n"] or 0)
        total_wins = int(totals["wins"] or 0)
        rows = self.conn.execute(
            "SELECT hand_id, seq, street, seat, action, is_hero FROM actions ORDER BY hand_id, seq, id"
        ).fetchall()
        by_hand: Dict[int, List[sqlite3.Row]] = {}
        for row in rows:
            by_hand.setdefault(int(row["hand_id"]), []).append(row)
        vpip = pfr = three_bet = three_bet_opps = 0
        post_agg = post_call = post_actions = 0
        for hand_id, acts in by_hand.items():
            pre = [a for a in acts if a["street"] == "preflop"]
            hero_pre = [a for a in pre if a["is_hero"]]
            actions_set = {a["action"] for a in hero_pre}
            if actions_set & {"call", "raise", "allin"}:
                vpip += 1
            if actions_set & {"raise", "allin"}:
                pfr += 1
            # 3bet: hero's first response after the first preflop raise.
            first_raise = next((i for i, a in enumerate(pre) if a["action"] in {"raise", "allin"}), None)
            if first_raise is not None:
                opener_is_hero = bool(pre[first_raise]["is_hero"])
                if not opener_is_hero:
                    for a in pre[first_raise + 1 :]:
                        if not a["is_hero"]:
                            continue
                        if a["action"] in {"fold", "call", "raise", "allin", "check"}:
                            three_bet_opps += 1
                            if a["action"] in {"raise", "allin"}:
                                three_bet += 1
                            break
            for a in acts:
                if a["is_hero"] and a["street"] in {"flop", "turn", "river"}:
                    post_actions += 1
                    if a["action"] in {"bet", "raise", "allin"}:
                        post_agg += 1
                    elif a["action"] == "call":
                        post_call += 1
        return {
            "hands": n_hands,
            "vpip": (vpip / n_hands) if n_hands else 0.0,
            "vpip_hands": vpip,
            "pfr": (pfr / n_hands) if n_hands else 0.0,
            "pfr_hands": pfr,
            "three_bet": (three_bet / three_bet_opps) if three_bet_opps else 0.0,
            "three_bet_hands": three_bet,
            "three_bet_opportunities": three_bet_opps,
            "aggression": (post_agg / (post_agg + post_call)) if (post_agg + post_call) else 0.0,
            "aggressive_actions": post_agg,
            "passive_actions": post_call,
            "postflop_actions": post_actions,
            "win_rate": (total_wins / n_hands) if n_hands else 0.0,
            "wins": total_wins,
        }

    def overview(self) -> Dict[str, Any]:
        hand_stats = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(hero_net),0) AS net, "
            "SUM(CASE WHEN hero_result='win' THEN 1 ELSE 0 END) AS wins FROM hands"
        ).fetchone()
        decision_stats = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(total_tokens),0) AS tokens, "
            "COALESCE(SUM(cost_cny),0) AS cost, "
            "SUM(CASE WHEN fallback=1 THEN 1 ELSE 0 END) AS fallbacks, "
            "SUM(CASE WHEN cached=1 THEN 1 ELSE 0 END) AS cached FROM ai_decisions"
        ).fetchone()
        curve_rows = self.conn.execute(
            "SELECT h.id, h.started_at, h.hero_net, s.source AS session, h.session_hand "
            "FROM hands h JOIN sessions s ON s.id=h.session_id ORDER BY h.started_at, h.id"
        ).fetchall()
        cumulative = 0.0
        curve = []
        for row in curve_rows:
            net = float(row["hero_net"] or 0.0)
            cumulative += net
            curve.append(
                {
                    "hand_id": int(row["id"]),
                    "started_at": row["started_at"],
                    "hero_net": net,
                    "cumulative_net": cumulative,
                    "session": row["session"],
                    "session_hand": row["session_hand"],
                }
            )
        hands = int(hand_stats["n"] or 0)
        return {
            "totals": {
                "hands": hands,
                "net": float(hand_stats["net"] or 0.0),
                "win_rate": (float(hand_stats["wins"] or 0) / hands) if hands else 0.0,
                "wins": int(hand_stats["wins"] or 0),
                "ai_decisions": int(decision_stats["n"] or 0),
                "ai_fallbacks": int(decision_stats["fallbacks"] or 0),
                "ai_cached": int(decision_stats["cached"] or 0),
                "total_tokens": int(decision_stats["tokens"] or 0),
                "cost_cny": float(decision_stats["cost"] or 0.0),
                "currency": "CNY",
            },
            "hero": self.hero_stats(),
            "equity_curve": curve,
        }

    # --------------------------------------------------------------- legacy data
    LEGACY_GLOBS = (
        "history_*_hands.csv",
        "history_*_actions.csv",
        "history_*.md",
    )

    def legacy_files(self, logs_dir: str) -> List[str]:
        found = set()
        for pattern in self.LEGACY_GLOBS:
            found.update(glob.glob(os.path.join(logs_dir, pattern)))
        return sorted(found)

    def migrate_legacy(self, logs_dir: str) -> Dict[str, Any]:
        """Import all old history CSV files idempotently and return counts."""
        hands_files = sorted(glob.glob(os.path.join(logs_dir, "history_*_hands.csv")))
        total_hands = 0
        total_actions = 0
        imported_sessions = 0
        skipped_sessions = 0
        details = []
        for hands_path in hands_files:
            stem = os.path.basename(hands_path)[:-len("_hands.csv")]
            actions_path = os.path.join(logs_dir, f"{stem}_actions.csv")
            existing = self.conn.execute("SELECT id FROM sessions WHERE source=?", (stem,)).fetchone()
            if existing is not None:
                skipped_sessions += 1
                continue
            with open(hands_path, encoding="utf-8", newline="") as fh:
                hand_rows = list(csv.DictReader(fh))
            action_rows: List[dict] = []
            if os.path.exists(actions_path):
                with open(actions_path, encoding="utf-8", newline="") as fh:
                    action_rows = list(csv.DictReader(fh))
            started_values = [r.get("started_at") for r in hand_rows if r.get("started_at")]
            started_at = min(started_values) if started_values else _now_iso()
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO sessions(source, label, started_at) VALUES(?,?,?)",
                    (stem, stem, started_at),
                )
                session_id = int(cur.lastrowid)
                mapping: Dict[int, int] = {}
                action_map: Dict[int, List[dict]] = {}
                for row in action_rows:
                    try:
                        hand_no = int(row.get("hand") or 0)
                    except (TypeError, ValueError):
                        continue
                    action_map.setdefault(hand_no, []).append(row)
                for row in hand_rows:
                    try:
                        hand_no = int(row.get("hand") or 0)
                    except (TypeError, ValueError):
                        continue
                    hcur = self.conn.execute(
                        "INSERT INTO hands(session_id, session_hand, started_at, ended_at, big_blind, "
                        "game_level, buy_in, hero_position, hero_cards, board, hero_stack_start, "
                        "hero_stack_end, hero_net, cumulative_net, hero_result, final_pot, "
                        "action_count, positions_summary, migrated) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                        (
                            session_id,
                            hand_no,
                            row.get("started_at") or "",
                            row.get("ended_at") or "",
                            _float_or_none(row.get("big_blind")),
                            format_game_level(row.get("big_blind")),
                            _float_or_none(row.get("buy_in")),
                            row.get("hero_position") or None,
                            row.get("hero_cards") or "",
                            row.get("board") or "",
                            _float_or_none(row.get("hero_stack_start")),
                            _float_or_none(row.get("hero_stack_end")),
                            _float_or_none(row.get("hero_net")),
                            _float_or_none(row.get("cumulative_net")),
                            row.get("hero_result") or "unknown",
                            _float_or_none(row.get("final_pot")),
                            _int_or_none(row.get("action_count")) or 0,
                            row.get("positions") or "",
                        ),
                    )
                    hand_id = int(hcur.lastrowid)
                    mapping[hand_no] = hand_id
                    total_hands += 1
                imported_actions = 0
                for hand_no, hand_id in mapping.items():
                    for a in action_map.get(hand_no, []):
                        self.conn.execute(
                            "INSERT INTO actions(hand_id, seq, street, detected_at, seat, position, "
                            "is_hero, action, raw_action, amount, stack_after, pot_after, board, hero_cards) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                hand_id,
                                _int_or_none(a.get("seq")),
                                a.get("street") or "",
                                a.get("detected_at") or "",
                                a.get("seat") or "",
                                a.get("position") or None,
                                1 if str(a.get("is_hero") or "0") == "1" else 0,
                                a.get("action") or "",
                                a.get("raw_action") or "",
                                _float_or_none(a.get("amount")),
                                _float_or_none(a.get("stack_after")),
                                _float_or_none(a.get("pot_after")),
                                a.get("board") or "",
                                a.get("hero_cards") or "",
                            ),
                        )
                        imported_actions += 1
                total_actions += imported_actions
                imported_sessions += 1
                self.conn.execute(
                    "INSERT OR REPLACE INTO legacy_migrations(source, migrated_at, hands, actions) VALUES(?,?,?,?)",
                    (stem, _now_iso(), len(mapping), imported_actions),
                )
            details.append({"source": stem, "hands": len(mapping), "actions": len(action_rows)})
        return {
            "sessions": imported_sessions,
            "skipped_sessions": skipped_sessions,
            "hands": total_hands,
            "actions": total_actions,
            "details": details,
        }

    def delete_legacy_files(self, logs_dir: str) -> List[str]:
        deleted = []
        for path in self.legacy_files(logs_dir):
            try:
                os.remove(path)
                deleted.append(path)
            except OSError:
                pass
        return deleted

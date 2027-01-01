"""Agent 7 : Ledger — Persistance SQLite, métriques d'asymétrie et export JSON pour le dashboard."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from bot.models import AgentEvent, ClosedTrade, PaperPosition, utc_now_iso


class LedgerAgent:
    """Enregistre en direct chaque position, trade clôturé, blocage et courbe d'équité."""

    name = "Ledger"

    def __init__(
        self,
        db_path: str | Path,
        state_json_path: str | Path,
        initial_capital_usd: float,
        realistic_friction: bool = True,
        stop_loss_pct: float = -0.25,
        take_profit_pct: float = 0.20,
        trailing_activation_pct: float = 0.15,
        max_position_pct: float = 0.20,
        ai_enabled: bool = False,
        ai_model: str = "qwen/qwen3.8-27b",
        ai_strategy: str = "equilibre",
        ai_discovery_mode: bool = True,
    ) -> None:
        self._db_path = Path(db_path)
        self._state_json_path = Path(state_json_path)
        self._initial_capital = float(initial_capital_usd)
        self._realistic_friction = realistic_friction
        self._stop_loss_pct = stop_loss_pct
        self._take_profit_pct = take_profit_pct
        self._trailing_activation_pct = trailing_activation_pct
        self._max_position_pct = max_position_pct
        self._ai_enabled = ai_enabled
        self._ai_model = ai_model
        self._ai_strategy = ai_strategy
        self._ai_discovery_mode = ai_discovery_mode

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_json_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mint TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT NOT NULL,
                    pair_address TEXT NOT NULL,
                    dex_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    entry_price_usd REAL NOT NULL,
                    effective_entry_price_usd REAL NOT NULL,
                    current_price_usd REAL NOT NULL,
                    highest_price_usd REAL NOT NULL,
                    quantity_tokens REAL NOT NULL,
                    invested_usd REAL NOT NULL,
                    entry_fee_usd REAL NOT NULL,
                    entry_slippage_pct REAL NOT NULL,
                    opened_at TEXT NOT NULL,
                    last_updated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    partial_tp_taken INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mint TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT NOT NULL,
                    pair_address TEXT NOT NULL,
                    dex_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    entry_price_usd REAL NOT NULL,
                    exit_price_usd REAL NOT NULL,
                    invested_usd REAL NOT NULL,
                    proceeds_usd REAL NOT NULL,
                    total_fees_usd REAL NOT NULL,
                    pnl_usd REAL NOT NULL,
                    pnl_pct REAL NOT NULL,
                    exit_reason TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    action TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    mint TEXT NOT NULL,
                    details TEXT NOT NULL,
                    level TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS equity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    equity_usd REAL NOT NULL,
                    cash_usd REAL NOT NULL,
                    open_positions INTEGER NOT NULL
                );
                """
            )
            defaults = {
                "initial_capital_usd": str(self._initial_capital),
                "cash_usd": str(self._initial_capital),
                "started_at": utc_now_iso(),
                "rugs_blocked": "0",
                "ai_vetoes": "0",
                "pairs_scanned": "0",
                "cycles_run": "0",
                "halted": "0",
                "halt_reason": "",
                "market_radar": "[]",
            }
            for key, val in defaults.items():
                conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (key, val))

            cols = {row["name"] for row in conn.execute("PRAGMA table_info(positions)").fetchall()}
            if "partial_tp_taken" not in cols:
                conn.execute("ALTER TABLE positions ADD COLUMN partial_tp_taken INTEGER NOT NULL DEFAULT 0")

    def _get_meta(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def _set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def _increment_meta(self, key: str, delta: int) -> int:
        current = int(self._get_meta(key, "0"))
        updated = current + delta
        self._set_meta(key, str(updated))
        return updated

    def get_cash_usd(self) -> float:
        return float(self._get_meta("cash_usd", str(self._initial_capital)))

    def set_cash_usd(self, cash: float) -> None:
        self._set_meta("cash_usd", f"{max(0.0, cash):.6f}")

    def is_halted(self) -> tuple[bool, str]:
        return self._get_meta("halted", "0") == "1", self._get_meta("halt_reason", "")

    def set_halted(self, halted: bool, reason: str = "") -> None:
        self._set_meta("halted", "1" if halted else "0")
        self._set_meta("halt_reason", reason)

    def record_cycle_stats(self, scanned_count: int) -> None:
        self._increment_meta("cycles_run", 1)
        if scanned_count > 0:
            self._increment_meta("pairs_scanned", scanned_count)

    def increment_rugs_blocked(self) -> int:
        return self._increment_meta("rugs_blocked", 1)

    def increment_ai_vetoes(self) -> int:
        return self._increment_meta("ai_vetoes", 1)

    def set_market_radar(self, items: list[dict[str, Any]]) -> None:
        self._set_meta("market_radar", json.dumps(items[:15], ensure_ascii=False))

    def log_event(self, event: AgentEvent) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO events (timestamp, agent, action, symbol, mint, details, level)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.timestamp,
                    event.agent,
                    event.action,
                    event.symbol,
                    event.mint,
                    event.details,
                    event.level,
                ),
            )

    def open_position(self, pos: PaperPosition) -> PaperPosition:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO positions (
                    mint, symbol, name, pair_address, dex_id, url,
                    entry_price_usd, effective_entry_price_usd, current_price_usd,
                    highest_price_usd, quantity_tokens, invested_usd,
                    entry_fee_usd, entry_slippage_pct, opened_at, last_updated_at, status, partial_tp_taken
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos.mint,
                    pos.symbol,
                    pos.name,
                    pos.pair_address,
                    pos.dex_id,
                    pos.url,
                    pos.entry_price_usd,
                    pos.effective_entry_price_usd,
                    pos.current_price_usd,
                    pos.highest_price_usd,
                    pos.quantity_tokens,
                    pos.invested_usd,
                    pos.entry_fee_usd,
                    pos.entry_slippage_pct,
                    pos.opened_at,
                    pos.last_updated_at,
                    "OPEN",
                    1 if pos.partial_tp_taken else 0,
                ),
            )
            pos.id = int(cur.lastrowid)
        cash = self.get_cash_usd()
        self.set_cash_usd(cash - pos.invested_usd)
        return pos

    def update_position_price(self, pos: PaperPosition) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE positions
                SET current_price_usd = ?, highest_price_usd = ?, last_updated_at = ?
                WHERE id = ?
                """,
                (pos.current_price_usd, pos.highest_price_usd, pos.last_updated_at, pos.id),
            )

    def close_position(
        self,
        pos: PaperPosition,
        exit_price_usd: float,
        proceeds_usd: float,
        exit_fee_usd: float,
        exit_reason: str,
    ) -> ClosedTrade:
        closed_at = utc_now_iso()
        total_fees = round(pos.entry_fee_usd + exit_fee_usd, 4)
        pnl_usd = round(proceeds_usd - pos.invested_usd, 4)
        pnl_pct = (pnl_usd / pos.invested_usd) if pos.invested_usd > 0 else 0.0

        with self._connect() as conn:
            conn.execute("DELETE FROM positions WHERE id = ?", (pos.id,))
            cur = conn.execute(
                """
                INSERT INTO trades (
                    mint, symbol, name, pair_address, dex_id, url,
                    entry_price_usd, exit_price_usd, invested_usd, proceeds_usd,
                    total_fees_usd, pnl_usd, pnl_pct, exit_reason, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos.mint,
                    pos.symbol,
                    pos.name,
                    pos.pair_address,
                    pos.dex_id,
                    pos.url,
                    pos.effective_entry_price_usd,
                    exit_price_usd,
                    pos.invested_usd,
                    proceeds_usd,
                    total_fees,
                    pnl_usd,
                    pnl_pct,
                    exit_reason,
                    pos.opened_at,
                    closed_at,
                ),
            )
            trade_id = int(cur.lastrowid)

        cash = self.get_cash_usd()
        self.set_cash_usd(cash + proceeds_usd)

        return ClosedTrade(
            id=trade_id,
            mint=pos.mint,
            symbol=pos.symbol,
            name=pos.name,
            pair_address=pos.pair_address,
            dex_id=pos.dex_id,
            url=pos.url,
            entry_price_usd=pos.effective_entry_price_usd,
            exit_price_usd=exit_price_usd,
            invested_usd=pos.invested_usd,
            proceeds_usd=proceeds_usd,
            total_fees_usd=total_fees,
            pnl_usd=pnl_usd,
            pnl_pct=pnl_pct,
            exit_reason=exit_reason,
            opened_at=pos.opened_at,
            closed_at=closed_at,
        )

    def partial_close_position(
        self,
        pos: PaperPosition,
        exit_fraction: float,
        exit_price_usd: float,
        proceeds_usd: float,
        exit_fee_usd: float,
        exit_reason: str,
    ) -> ClosedTrade:
        """Clôture partiellement une position (ex: 50 %) et laisse le reste courir à Break-Even."""
        closed_at = utc_now_iso()
        fraction = min(0.99, max(0.01, float(exit_fraction)))
        qty_sold = pos.quantity_tokens * fraction
        invested_slice = round(pos.invested_usd * fraction, 4)
        entry_fee_slice = round(pos.entry_fee_usd * fraction, 4)
        total_fees = round(entry_fee_slice + exit_fee_usd, 4)
        pnl_usd = round(proceeds_usd - invested_slice, 4)
        pnl_pct = (pnl_usd / invested_slice) if invested_slice > 0 else 0.0

        rem_qty = max(0.0, pos.quantity_tokens - qty_sold)
        rem_invested = max(0.0, round(pos.invested_usd - invested_slice, 4))
        rem_entry_fee = max(0.0, round(pos.entry_fee_usd - entry_fee_slice, 4))

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE positions
                SET quantity_tokens = ?, invested_usd = ?, entry_fee_usd = ?,
                    current_price_usd = ?, highest_price_usd = ?, last_updated_at = ?,
                    partial_tp_taken = 1
                WHERE id = ?
                """,
                (
                    rem_qty,
                    rem_invested,
                    rem_entry_fee,
                    pos.current_price_usd,
                    pos.highest_price_usd,
                    pos.last_updated_at,
                    pos.id,
                ),
            )
            cur = conn.execute(
                """
                INSERT INTO trades (
                    mint, symbol, name, pair_address, dex_id, url,
                    entry_price_usd, exit_price_usd, invested_usd, proceeds_usd,
                    total_fees_usd, pnl_usd, pnl_pct, exit_reason, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos.mint,
                    pos.symbol,
                    pos.name,
                    pos.pair_address,
                    pos.dex_id,
                    pos.url,
                    pos.effective_entry_price_usd,
                    exit_price_usd,
                    invested_slice,
                    proceeds_usd,
                    total_fees,
                    pnl_usd,
                    pnl_pct,
                    exit_reason,
                    pos.opened_at,
                    closed_at,
                ),
            )
            trade_id = int(cur.lastrowid)

        cash = self.get_cash_usd()
        self.set_cash_usd(cash + proceeds_usd)

        return ClosedTrade(
            id=trade_id,
            mint=pos.mint,
            symbol=pos.symbol,
            name=pos.name,
            pair_address=pos.pair_address,
            dex_id=pos.dex_id,
            url=pos.url,
            entry_price_usd=pos.effective_entry_price_usd,
            exit_price_usd=exit_price_usd,
            invested_usd=invested_slice,
            proceeds_usd=proceeds_usd,
            total_fees_usd=total_fees,
            pnl_usd=pnl_usd,
            pnl_pct=pnl_pct,
            exit_reason=exit_reason,
            opened_at=pos.opened_at,
            closed_at=closed_at,
        )

    def get_open_positions(self) -> list[PaperPosition]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM positions ORDER BY id DESC").fetchall()
        positions: list[PaperPosition] = []
        for r in rows:
            data = dict(r)
            data["partial_tp_taken"] = bool(data.get("partial_tp_taken", 0))
            positions.append(PaperPosition(**data))
        return positions

    def get_closed_trades(self, limit: int = 100) -> list[ClosedTrade]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [ClosedTrade(**dict(r)) for r in rows]

    def record_equity_point(self, equity_usd: float, cash_usd: float, open_count: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO equity_history (timestamp, equity_usd, cash_usd, open_positions)
                VALUES (?, ?, ?, ?)
                """,
                (utc_now_iso(), round(equity_usd, 4), round(cash_usd, 4), open_count),
            )

    def build_snapshot(self) -> dict[str, Any]:
        open_positions = self.get_open_positions()
        closed_trades = self.get_closed_trades(limit=200)
        cash_usd = self.get_cash_usd()
        initial_cap = float(self._get_meta("initial_capital_usd", str(self._initial_capital)))
        unrealized_value = sum(p.unrealized_value_usd for p in open_positions)
        equity_usd = cash_usd + unrealized_value
        net_pnl_usd = equity_usd - initial_cap
        multiplier = (equity_usd / initial_cap) if initial_cap > 0 else 1.0

        wins = [t for t in closed_trades if t.pnl_usd > 0]
        losses = [t for t in closed_trades if t.pnl_usd <= 0]
        avg_win = (sum(t.pnl_usd for t in wins) / len(wins)) if wins else 0.0
        avg_loss = (abs(sum(t.pnl_usd for t in losses)) / len(losses)) if losses else 0.0
        win_rate = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
        asymmetry = (avg_win / avg_loss) if avg_loss > 0 else (avg_win if avg_win > 0 else 0.0)
        total_fees_paid = sum(t.total_fees_usd for t in closed_trades) + sum(
            p.entry_fee_usd for p in open_positions
        )

        with self._connect() as conn:
            ev_rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 80").fetchall()
            imp_rows = conn.execute(
                "SELECT * FROM events WHERE action != 'SCAN' ORDER BY id DESC LIMIT 60"
            ).fetchall()
            eq_rows = conn.execute(
                "SELECT timestamp, equity_usd, cash_usd, open_positions FROM equity_history ORDER BY id DESC LIMIT 200"
            ).fetchall()

        halted, halt_reason = self.is_halted()
        try:
            market_radar = json.loads(self._get_meta("market_radar", "[]"))
        except ValueError:
            market_radar = []

        return {
            "summary": {
                "initial_capital_usd": round(initial_cap, 2),
                "cash_usd": round(cash_usd, 2),
                "equity_usd": round(equity_usd, 2),
                "net_pnl_usd": round(net_pnl_usd, 2),
                "net_pnl_pct": round((net_pnl_usd / initial_cap * 100.0) if initial_cap > 0 else 0.0, 2),
                "multiplier": round(multiplier, 3),
                "win_rate_pct": round(win_rate, 1),
                "avg_win_usd": round(avg_win, 2),
                "avg_loss_usd": round(avg_loss, 2),
                "asymmetry_ratio": round(asymmetry, 2),
                "total_fees_paid_usd": round(total_fees_paid, 3),
                "rugs_blocked": int(self._get_meta("rugs_blocked", "0")),
                "ai_vetoes": int(self._get_meta("ai_vetoes", "0")),
                "ai_enabled": self._ai_enabled,
                "ai_model": self._ai_model,
                "ai_strategy": self._ai_strategy,
                "ai_discovery_mode": self._ai_discovery_mode,
                "pairs_scanned": int(self._get_meta("pairs_scanned", "0")),
                "cycles_run": int(self._get_meta("cycles_run", "0")),
                "open_count": len(open_positions),
                "closed_count": len(closed_trades),
                "wins_count": len(wins),
                "losses_count": len(losses),
                "halted": halted,
                "halt_reason": halt_reason,
                "started_at": self._get_meta("started_at", utc_now_iso()),
                "updated_at": utc_now_iso(),
                "realistic_friction": self._realistic_friction,
                "stop_loss_pct": self._stop_loss_pct,
                "take_profit_pct": self._take_profit_pct,
                "trailing_activation_pct": self._trailing_activation_pct,
                "max_position_pct": self._max_position_pct,
            },
            "open_positions": [
                {
                    "id": p.id,
                    "mint": p.mint,
                    "symbol": p.symbol,
                    "name": p.name,
                    "dex_id": p.dex_id,
                    "url": p.url,
                    "entry_price_usd": p.effective_entry_price_usd,
                    "current_price_usd": p.current_price_usd,
                    "highest_price_usd": p.highest_price_usd,
                    "invested_usd": round(p.invested_usd, 2),
                    "entry_fee_usd": round(p.entry_fee_usd, 3),
                    "unrealized_value_usd": round(p.unrealized_value_usd, 2),
                    "unrealized_pnl_usd": round(p.unrealized_pnl_usd, 2),
                    "unrealized_pnl_pct": round(p.unrealized_pnl_pct * 100.0, 2),
                    "partial_tp_taken": p.partial_tp_taken,
                    "opened_at": p.opened_at,
                }
                for p in open_positions
            ],
            "closed_trades": [
                {
                    "id": t.id,
                    "mint": t.mint,
                    "symbol": t.symbol,
                    "name": t.name,
                    "dex_id": t.dex_id,
                    "url": t.url,
                    "entry_price_usd": t.entry_price_usd,
                    "exit_price_usd": t.exit_price_usd,
                    "invested_usd": round(t.invested_usd, 2),
                    "proceeds_usd": round(t.proceeds_usd, 2),
                    "total_fees_usd": round(t.total_fees_usd, 3),
                    "pnl_usd": round(t.pnl_usd, 2),
                    "pnl_pct": round(t.pnl_pct * 100.0, 2),
                    "exit_reason": t.exit_reason,
                    "opened_at": t.opened_at,
                    "closed_at": t.closed_at,
                }
                for t in closed_trades
            ],
            "events": [dict(r) for r in ev_rows],
            "important_events": [dict(r) for r in imp_rows],
            "market_radar": market_radar,
            "equity_history": [dict(r) for r in reversed(eq_rows)],
        }

    def export_snapshot(self) -> dict[str, Any]:
        snapshot = self.build_snapshot()
        tmp_path = self._state_json_path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2, ensure_ascii=False)
        tmp_path.replace(self._state_json_path)
        return snapshot

    def reset_portfolio(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM positions;
                DELETE FROM trades;
                DELETE FROM events;
                DELETE FROM equity_history;
                """
            )
        self._set_meta("cash_usd", str(self._initial_capital))
        self._set_meta("started_at", utc_now_iso())
        self._set_meta("rugs_blocked", "0")
        self._set_meta("ai_vetoes", "0")
        self._set_meta("pairs_scanned", "0")
        self._set_meta("cycles_run", "0")
        self._set_meta("halted", "0")
        self._set_meta("halt_reason", "")
        self._set_meta("market_radar", "[]")
        self.export_snapshot()

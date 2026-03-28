#!/usr/bin/env python3
"""
将 dailyapi 的 SQLite（默认 a_daily_quant.db）中非「自选/持仓」表迁入主系统 stock.db。

- 跳过表: holdings（自选清单不迁移）。
- 其余表在目标库中带 user_id（TEXT），与主系统 followed_stock.user_id 等对齐，便于按用户区分数据。
- 唯一约束在目标库中升级为包含 user_id（strategy_params 仍为 strategy_id + param_key）。

用法:
  python migrate_to_stockdb.py --user-id <与主系统一致的 userId>
  python migrate_to_stockdb.py --dry-run

目标库路径:
  1) --dest 显式指定
  2) 与 Go/dailyapi 相同：watchlist_stockdb.stock_db_path()（须设置 AI_DATA_DIR）
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

import watchlist_stockdb

SKIP_TABLES = frozenset({"holdings", "sqlite_sequence"})
EXPECTED_TABLES = frozenset(
    {
        "strategies",
        "strategy_params",
        "holding_analysis",
        "daily_selections",
        "daily_metrics",
        "intraday_logs",
    }
)
SRC_ALIAS = "srcdb"


def default_dest_path() -> str:
    return str(watchlist_stockdb.stock_db_path())


def connect_rw(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60.0)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def ensure_dest_schema(c: sqlite3.Cursor) -> None:
    """目标表结构与 dailyapi 一致，但去掉对 holdings 的外键，并增加 user_id + 复合唯一索引。"""
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS strategies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug VARCHAR(50) NOT NULL,
            name VARCHAR(100) NOT NULL,
            description VARCHAR(255),
            category VARCHAR(50) DEFAULT 'general',
            template_content TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id TEXT NOT NULL DEFAULT '',
            UNIQUE (user_id, slug)
        );

        CREATE TABLE IF NOT EXISTS strategy_params (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INT NOT NULL,
            param_key VARCHAR(50) NOT NULL,
            param_value VARCHAR(255),
            description VARCHAR(255),
            user_id TEXT NOT NULL DEFAULT '',
            UNIQUE (strategy_id, param_key)
        );

        CREATE TABLE IF NOT EXISTS holding_analysis (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol VARCHAR(20) NOT NULL,
            analysis_date DATE NOT NULL,
            mode VARCHAR(20) DEFAULT 'multi_agent',
            price DECIMAL(10, 4),
            ma20 DECIMAL(10, 4),
            z_score DECIMAL(10, 4) DEFAULT 0,
            trend_signal VARCHAR(50),
            composite_score INT,
            ai_analysis TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id TEXT NOT NULL DEFAULT '',
            UNIQUE (user_id, symbol, analysis_date, mode)
        );

        CREATE TABLE IF NOT EXISTS daily_selections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            selection_date DATE NOT NULL,
            symbol VARCHAR(20) NOT NULL,
            name VARCHAR(100),
            close_price DECIMAL(10, 4),
            volume_ratio DECIMAL(10, 2),
            composite_score INT,
            ai_analysis TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id TEXT NOT NULL DEFAULT '',
            UNIQUE (user_id, selection_date, symbol)
        );

        CREATE TABLE IF NOT EXISTS daily_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol VARCHAR(20) NOT NULL,
            date DATE NOT NULL,
            price DECIMAL(10, 4),
            change_pct DECIMAL(10, 2),
            ma5 DECIMAL(10, 4),
            ma20 DECIMAL(10, 4),
            ma60 DECIMAL(10, 4),
            rsi DECIMAL(10, 2),
            kdj_k DECIMAL(10, 2),
            kdj_d DECIMAL(10, 2),
            macd_dif DECIMAL(10, 4),
            macd_dea DECIMAL(10, 4),
            macd_macd DECIMAL(10, 4),
            volume_ratio DECIMAL(10, 2),
            composite_score INT,
            rating VARCHAR(20),
            pattern_flags TEXT,
            score_breakdown JSON,
            score_details JSON,
            operation_suggestion TEXT,
            stop_loss_suggest DECIMAL(10, 2),
            atr_pct DECIMAL(10, 2),
            price_vs_high120 DECIMAL(10, 4),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id TEXT NOT NULL DEFAULT '',
            UNIQUE (user_id, symbol, date)
        );

        CREATE TABLE IF NOT EXISTS intraday_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol VARCHAR(20) NOT NULL,
            analysis_time DATETIME DEFAULT CURRENT_TIMESTAMP,
            price DECIMAL(10, 4),
            change_pct DECIMAL(10, 2),
            ai_content TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id TEXT NOT NULL DEFAULT ''
        );
        """
    )


def list_user_tables(conn: sqlite3.Connection) -> list[str]:
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return [r[0] for r in cur.fetchall()]


def pragma_table_cols(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    cur = conn.execute(f'PRAGMA {schema}.table_info("{table}")')
    return [row[1] for row in cur.fetchall()]


def attach_src(dest: sqlite3.Connection, src_path: str) -> None:
    dest.execute(f"ATTACH DATABASE ? AS {SRC_ALIAS}", (str(src_path),))


def detach_src(dest: sqlite3.Connection) -> None:
    dest.execute(f"DETACH DATABASE {SRC_ALIAS}")


def changes_delta(conn: sqlite3.Connection, fn) -> int:
    before = conn.total_changes
    fn()
    return conn.total_changes - before


def migrate_strategies(dest: sqlite3.Connection, user_id: str) -> int:
    src_cols = [c for c in pragma_table_cols(dest, SRC_ALIAS, "strategies") if c != "user_id"]
    cols_sql = ", ".join(f'"{c}"' for c in src_cols + ["user_id"])
    select_sql = ", ".join(f's."{c}"' for c in src_cols) + ", ?"
    sql = f"""
    INSERT OR IGNORE INTO strategies ({cols_sql})
    SELECT {select_sql}
    FROM {SRC_ALIAS}.strategies AS s
    """
    return changes_delta(dest, lambda: dest.execute(sql, (user_id,)))


def migrate_strategy_params(dest: sqlite3.Connection, user_id: str) -> int:
    src_cols = [c for c in pragma_table_cols(dest, SRC_ALIAS, "strategy_params") if c != "user_id"]
    cols_sql = ", ".join(f'"{c}"' for c in src_cols + ["user_id"])
    select_sql = ", ".join(f's."{c}"' for c in src_cols) + ", ?"
    sql = f"""
    INSERT OR IGNORE INTO strategy_params ({cols_sql})
    SELECT {select_sql}
    FROM {SRC_ALIAS}.strategy_params AS s
    """
    return changes_delta(dest, lambda: dest.execute(sql, (user_id,)))


def migrate_simple_copy(
    dest: sqlite3.Connection,
    table: str,
    user_id: str,
    dedupe_cols: list[str],
) -> int:
    """从 srcdb 插入到 main；按 user_id + dedupe_cols 去重。"""
    src_cols = pragma_table_cols(dest, SRC_ALIAS, table)
    dest_cols = pragma_table_cols(dest, "main", table)
    data_cols = [c for c in src_cols if c in dest_cols and c != "user_id"]
    if "user_id" not in dest_cols:
        raise RuntimeError(f"dest.{table} 缺少 user_id 列")

    ins_cols = ", ".join(f'"{c}"' for c in data_cols + ["user_id"])
    sel_cols = ", ".join(f's."{c}"' for c in data_cols) + ", ?"
    where_parts = [f'd."{k}" IS s."{k}"' for k in dedupe_cols]
    where_clause = " AND ".join(where_parts)
    sql = f"""
    INSERT INTO "{table}" ({ins_cols})
    SELECT {sel_cols}
    FROM {SRC_ALIAS}."{table}" AS s
    WHERE NOT EXISTS (
      SELECT 1 FROM "{table}" AS d
      WHERE d.user_id = ? AND {where_clause}
    )
    """
    return changes_delta(dest, lambda: dest.execute(sql, (user_id, user_id)))


def main() -> int:
    parser = argparse.ArgumentParser(description="dailyapi → stock.db 迁移（跳过 holdings，带 user_id）")
    parser.add_argument(
        "--source",
        default=str(Path(__file__).resolve().parent / "a_daily_quant.db"),
        help="dailyapi 源 SQLite 路径",
    )
    parser.add_argument(
        "--dest",
        default="",
        help="主系统 stock.db；默认与 Go/dailyapi 相同（canonical_stock_database_dir/stock.db）",
    )
    parser.add_argument(
        "--user-id",
        default="",
        help="主系统用户 ID，写入各表 user_id（与 followed_stock.user_id 一致）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只统计源表行数，不写目标库")
    args = parser.parse_args()

    dest_path = args.dest.strip() or default_dest_path()
    user_id = args.user_id.strip()
    if not user_id and not args.dry_run:
        print("错误: 非 dry-run 时必须指定 --user-id（与主系统用户一致）。", file=sys.stderr)
        return 2

    src_path = Path(args.source).expanduser()
    if not src_path.is_file():
        print(f"错误: 源库不存在: {src_path}", file=sys.stderr)
        return 1

    src = sqlite3.connect(str(src_path), timeout=60.0)
    try:
        tables = list_user_tables(src)
    finally:
        src.close()

    unexpected = [t for t in tables if t not in SKIP_TABLES and t not in EXPECTED_TABLES]
    if unexpected:
        print(
            f"提示: 源库存在未配置的表 {unexpected}，请手工处理或扩展本脚本。",
            file=sys.stderr,
        )

    if args.dry_run:
        src = sqlite3.connect(str(src_path), timeout=60.0)
        try:
            print(f"[dry-run] 源: {src_path}")
            print(f"[dry-run] 目标将是: {dest_path}")
            print(f"[dry-run] user_id: {user_id or '(未指定)'}")
            for t in sorted(set(tables) - SKIP_TABLES):
                try:
                    n = src.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    print(f"  {t}: {n} 行")
                except sqlite3.Error as e:
                    print(f"  {t}: 读取失败 {e}")
        finally:
            src.close()
        return 0

    dest = connect_rw(dest_path)
    try:
        cur = dest.cursor()
        ensure_dest_schema(cur)
        dest.commit()

        attach_src(dest, str(src_path))
        try:
            total = 0
            if "strategies" in tables:
                n = migrate_strategies(dest, user_id)
                total += n
                print(f"strategies: 变更 {n} 行 (INSERT OR IGNORE)")
            if "strategy_params" in tables:
                n = migrate_strategy_params(dest, user_id)
                total += n
                print(f"strategy_params: 变更 {n} 行 (INSERT OR IGNORE)")
            if "holding_analysis" in tables:
                n = migrate_simple_copy(
                    dest, "holding_analysis", user_id, ["symbol", "analysis_date", "mode"]
                )
                total += n
                print(f"holding_analysis: 插入约 {n} 行")
            if "daily_selections" in tables:
                n = migrate_simple_copy(
                    dest, "daily_selections", user_id, ["selection_date", "symbol"]
                )
                total += n
                print(f"daily_selections: 插入约 {n} 行")
            if "daily_metrics" in tables:
                n = migrate_simple_copy(dest, "daily_metrics", user_id, ["symbol", "date"])
                total += n
                print(f"daily_metrics: 插入约 {n} 行")
            if "intraday_logs" in tables:
                n = migrate_simple_copy(
                    dest,
                    "intraday_logs",
                    user_id,
                    ["symbol", "analysis_time", "created_at"],
                )
                total += n
                print(f"intraday_logs: 插入约 {n} 行")

            dest.commit()
            print(
                f"完成: 目标 {dest_path}，本次影响行数合计 {total}（SQLite total_changes，含 OR IGNORE 跳过时不增加）。"
            )
        finally:
            detach_src(dest)
    finally:
        dest.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

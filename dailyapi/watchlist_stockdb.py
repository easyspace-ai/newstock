"""
自选股与主系统 stock.db.followed_stock 对齐（与 Go appenv.StockDatabaseDir + stockdb.InitStockDatabase 同源）。

stock.db 唯一路径（与 backend/cmd/server 一致）:
  AI_DATA_DIR（必填）→ 该目录下的 stock.db

可从环境变量或仓库 backend/.env 读取 AI_DATA_DIR（本地 uvicorn 未注入环境时读 .env）。

WATCHLIST_USER_ID — 默认 default，与后端 X-User-Id 为空时的行为一致
DAILYAPI_UNIFIED_WATCHLIST — 设为 0/false/off 时回退到本地 MySQL holdings 表
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

_re_pref = re.compile(r"^(sh|sz|bj)(\d{6})$", re.I)
_re_suf = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$", re.I)


def normalize_watchlist_symbol(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    m = _re_suf.match(s.upper())
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    m = _re_pref.match(s.strip())
    if m:
        return f"{m.group(2)}.{m.group(1).upper()}"
    if re.fullmatch(r"\d{6}", s):
        code = s
        if code[0] in ("6", "5", "9"):
            return f"{code}.SH"
        return f"{code}.SZ"
    return s.upper()


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _backend_dotenv_path() -> Path:
    return _repo_root() / "backend" / ".env"


def _parse_dotenv_value(env_path: Path, key: str) -> str:
    if not env_path.is_file():
        return ""
    try:
        prefix = f"{key}="
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if not line.startswith(prefix):
                continue
            val = line.split("=", 1)[1].strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            return val.strip()
    except OSError:
        pass
    return ""


def canonical_stock_database_dir() -> str:
    """与 Go appenv.DataRootDir() 一致：仅 AI_DATA_DIR，未设置返回空串。"""
    d = os.environ.get("AI_DATA_DIR", "").strip()
    if d:
        return str(Path(d).expanduser())
    d = _parse_dotenv_value(_backend_dotenv_path(), "AI_DATA_DIR")
    if d:
        return str(Path(d).expanduser())
    return ""


def stock_db_path() -> Path:
    d = canonical_stock_database_dir()
    if not d:
        raise RuntimeError(
            "AI_DATA_DIR 未设置：请在环境变量或 backend/.env 中配置统一数据根（stock.db 位于其下）。"
        )
    return Path(d) / "stock.db"


def watchlist_user_id() -> str:
    return (os.environ.get("WATCHLIST_USER_ID", "default") or "default").strip()


def use_unified_watchlist() -> bool:
    v = os.environ.get("DAILYAPI_UNIFIED_WATCHLIST", "1").strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    return True


def _open_stock_db() -> Optional[sqlite3.Connection]:
    p = stock_db_path()
    if not p.exists():
        return None
    conn = sqlite3.connect(str(p), timeout=60.0)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_followed_rows(uid: str) -> List[sqlite3.Row]:
    conn = _open_stock_db()
    if conn is None:
        return []
    try:
        cur = conn.execute(
            """
            SELECT stock_code, stock_name, note, cost_price, quantity, sort,
                   is_starred, created_at
            FROM followed_stock
            WHERE user_id = ? AND deleted_at IS NULL
            ORDER BY sort ASC, id ASC
            """,
            (uid,),
        )
        return list(cur.fetchall())
    finally:
        conn.close()


def row_to_holding_dict(r: sqlite3.Row) -> Dict[str, Any]:
    code = r["stock_code"]
    qty = r["quantity"]
    try:
        position_size = int(round(float(qty))) if qty is not None else 0
    except (TypeError, ValueError):
        position_size = 0
    try:
        cost = float(r["cost_price"] or 0)
    except (TypeError, ValueError):
        cost = 0.0
    starred = r["is_starred"]
    if isinstance(starred, bool):
        is_starred = starred
    else:
        is_starred = bool(int(starred or 0))
    note = r["note"] or ""
    created = r["created_at"]
    return {
        "symbol": code,
        "name": r["stock_name"] or code,
        "type": "stock",
        "asset_type": "stock",
        "cost_price": cost,
        "position_size": position_size,
        "added_at": created,
        "is_starred": is_starred,
        "notes": note,
    }


def get_all_holdings_unified(
    daily_conn_factory,
    analysis_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    uid = watchlist_user_id()
    rows = fetch_followed_rows(uid)
    if not rows:
        return []

    out = [row_to_holding_dict(r) for r in rows]
    if not analysis_date:
        return out

    symbols = [x["symbol"] for x in out]
    score_by_symbol: Dict[str, Any] = {}
    try:
        conn = daily_conn_factory()
        try:
            with conn.cursor() as cursor:
                ph = ",".join(["%s"] * len(symbols))
                cursor.execute(
                    f"""
                    SELECT symbol, composite_score FROM holding_analysis
                    WHERE analysis_date = %s AND mode = 'multi_agent' AND symbol IN ({ph})
                    """,
                    [analysis_date, *symbols],
                )
                for sr in cursor.fetchall():
                    score_by_symbol[sr["symbol"]] = sr.get("composite_score")
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️ unified watchlist: skip score merge: {e}")

    for item in out:
        if item["symbol"] in score_by_symbol:
            item["composite_score"] = score_by_symbol[item["symbol"]]
    return out


def upsert_followed(
    symbol: str,
    name: str,
    cost_price: float = 0.0,
    position_size: int = 0,
    asset_type: str = "stock",
) -> bool:
    _ = asset_type
    sym = normalize_watchlist_symbol(symbol)
    if not sym:
        return False
    p = stock_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    uid = watchlist_user_id()
    conn = sqlite3.connect(str(p), timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        cur = conn.execute(
            "SELECT id, deleted_at FROM followed_stock WHERE user_id = ? AND stock_code = ?",
            (uid, sym),
        )
        row = cur.fetchone()
        if row:
            rid = row[0]
            conn.execute(
                """
                UPDATE followed_stock SET deleted_at = NULL, stock_name = ?, cost_price = ?,
                quantity = ?, updated_at = datetime('now') WHERE id = ?
                """,
                (name or sym, cost_price, float(position_size), rid),
            )
        else:
            cur = conn.execute(
                "SELECT COALESCE(MAX(sort), 0) FROM followed_stock WHERE user_id = ? AND deleted_at IS NULL",
                (uid,),
            )
            max_sort = cur.fetchone()[0] or 0
            conn.execute(
                """
                INSERT INTO followed_stock
                (stock_code, stock_name, note, is_starred, cost_price, quantity, sort, user_id, created_at, updated_at)
                VALUES (?, ?, '', 0, ?, ?, ?, ?, datetime('now'), datetime('now'))
                """,
                (sym, name or sym, cost_price, float(position_size), max_sort + 1, uid),
            )
        conn.commit()
        print(f"✅ [stock.db] 已关注: {name} ({sym})")
        return True
    except Exception as e:
        print(f"❌ unified upsert_followed: {e}")
        conn.rollback()
        return False
    finally:
        conn.close()


def remove_followed(symbol: str) -> bool:
    sym = normalize_watchlist_symbol(symbol)
    if not sym:
        return False
    p = stock_db_path()
    if not p.exists():
        return False
    uid = watchlist_user_id()
    conn = sqlite3.connect(str(p), timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        cur = conn.execute(
            "UPDATE followed_stock SET deleted_at = datetime('now') WHERE user_id = ? AND stock_code = ? AND deleted_at IS NULL",
            (uid, sym),
        )
        conn.commit()
        ok = cur.rowcount > 0
        if ok:
            print(f"✅ [stock.db] 已取消关注: {sym}")
        return ok
    except Exception as e:
        print(f"❌ unified remove_followed: {e}")
        return False
    finally:
        conn.close()


def update_followed_cost(symbol: str, cost_price: Optional[float], position_size: Optional[int]) -> bool:
    sym = normalize_watchlist_symbol(symbol)
    if not sym:
        return False
    p = stock_db_path()
    if not p.exists():
        return False
    uid = watchlist_user_id()
    updates = []
    params: List[Any] = []
    if cost_price is not None:
        updates.append("cost_price = ?")
        params.append(cost_price)
    if position_size is not None:
        updates.append("quantity = ?")
        params.append(float(position_size))
    if not updates:
        return False
    updates.append("updated_at = datetime('now')")
    params.extend([uid, sym])
    conn = sqlite3.connect(str(p), timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        sql = f"UPDATE followed_stock SET {', '.join(updates)} WHERE user_id = ? AND stock_code = ? AND deleted_at IS NULL"
        cur = conn.execute(sql, tuple(params))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        print(f"❌ unified update_followed_cost: {e}")
        return False
    finally:
        conn.close()


def toggle_star(symbol: str) -> Optional[bool]:
    sym = normalize_watchlist_symbol(symbol)
    if not sym:
        return None
    p = stock_db_path()
    if not p.exists():
        return None
    uid = watchlist_user_id()
    conn = sqlite3.connect(str(p), timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        cur = conn.execute(
            "SELECT is_starred FROM followed_stock WHERE user_id = ? AND stock_code = ? AND deleted_at IS NULL",
            (uid, sym),
        )
        row = cur.fetchone()
        if not row:
            return None
        cur_val = row[0]
        is_on = bool(int(cur_val)) if cur_val is not None else False
        new_val = 0 if is_on else 1
        conn.execute(
            "UPDATE followed_stock SET is_starred = ?, updated_at = datetime('now') WHERE user_id = ? AND stock_code = ? AND deleted_at IS NULL",
            (new_val, uid, sym),
        )
        conn.commit()
        return bool(new_val)
    except Exception as e:
        print(f"❌ unified toggle_star: {e}")
        return None
    finally:
        conn.close()

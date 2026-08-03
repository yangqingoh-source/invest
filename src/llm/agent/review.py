r"""
交割单逐日复盘 Team
====================
建立一个 Team，对交割单进行逐日复盘。每天根据：
- 前几天相关新闻舆情
- 股票行情（来自 SQLite 数据库）
- 过去的交易哲学

对交割单中的股票操作进行总结，输出每日决策依据和交易哲学。
结果保存到 D:/code/invest/result/review/ 目录下的 Excel 文件中。

用法:
    python src/llm/agent/review.py                    # 复盘全部日期
    python src/llm/agent/review.py --start 20240301   # 从指定日期开始
    python src/llm/agent/review.py --date 20240301    # 只复盘指定日期
"""

import os
import sys
import re
import json
import time
import traceback
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd
import yaml
import requests
from loguru import logger
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

from agno.agent import Agent
from agno.run.agent import RunEvent
from agno.team import Team
from agno.run.team import TeamRunEvent

# ── 路径配置 ────────────────────────────────────────────────
# 兼容脚本运行和 PyCharm Console（console 中无 __file__）
try:
    _REVIEW_DIR = Path(__file__).resolve().parent
except NameError:
    _REVIEW_DIR = Path.cwd() / "src" / "llm" / "agent"

# agent → llm → src → 项目根目录
_PROJECT_ROOT = _REVIEW_DIR.parents[3]
_DELIVERY_PATH = str(_PROJECT_ROOT / "data" / "交割单.xlsx")
_RESULT_DIR = str(_PROJECT_ROOT / "result" / "review")
_CONFIG_PATH = str(_PROJECT_ROOT / "src" / "config" / "sysConfig.yaml")

# 兜底：如果路径解析不正确，使用其他项目的硬编码方式
if not os.path.isfile(_CONFIG_PATH):
    _CONFIG_PATH = "D:/code/invest/src/config/sysConfig.yaml"
    _PROJECT_ROOT = Path("D:/code/invest")

os.makedirs(_RESULT_DIR, exist_ok=True)

# ── 将项目根目录加入 sys.path ───────────────────────────────
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# ── 数据库路径 ──────────────────────────────────────────────
def _get_db_path() -> str:
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    base_dir = cfg.get("base_dir", "")
    db_path = cfg["database"]["sqlite_path"]
    if base_dir and not os.path.isabs(db_path):
        db_path = os.path.join(base_dir, db_path)
    return db_path

_DB_PATH = _get_db_path()

# ── LLM 模型 ────────────────────────────────────────────────
from src.llm.model.common_llm import llm


# ═══════════════════════════════════════════════════════════════
# 全局状态：交易哲学
# ═══════════════════════════════════════════════════════════════

_TRADING_PHILOSOPHY_FILE = os.path.join(_RESULT_DIR, "trading_philosophy.json")

# 初始交易哲学（会根据复盘逐步演进）
_INITIAL_PHILOSOPHY = {
    "version": 0,
    "updated_at": "",
    "philosophy": {
        "核心理念": "监控新闻舆情，判断舆情关注度、持续性和影响广度，对涉及的核心股票在舆情发酵期买入，超短线持有（中位1天、均值1.8天，55%持仓仅1天、12%当日买卖，90%在3天内）",
        "选股原则": [],
        "买入规则": [],
        "卖出规则": [],
        "仓位管理": [],
        "风控规则": [],
        "市场环境判断": [],
        "经验教训": [],
    }
}


def load_philosophy() -> dict:
    """加载已保存的交易哲学，若不存在则返回初始版本"""
    if os.path.exists(_TRADING_PHILOSOPHY_FILE):
        with open(_TRADING_PHILOSOPHY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return _INITIAL_PHILOSOPHY.copy()


def save_philosophy(philosophy: dict):
    """保存交易哲学到 JSON 文件"""
    philosophy["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(_TRADING_PHILOSOPHY_FILE, "w", encoding="utf-8") as f:
        json.dump(philosophy, f, ensure_ascii=False, indent=2)


# ═══════════════════════════════════════════════════════════════
# 用户自定义规则 — 作为股票池筛选的硬性条件
# ═══════════════════════════════════════════════════════════════

USER_RULES = [
    {
        "id": "rule_001",
        "name": "近期涨停筛",
        "description": "过去 5 个交易日中有过涨停（涨跌幅 ≥ 9.8% 或收盘价接近涨停价），"
                       "说明该股票近期有资金关注和短线热度。涨停可以是首板或连板，但不能是连续缩量一字板。",
        "type": "filter",  # filter=筛选型, score=评分型
        "apply_to": "all",
        "params": {"lookback_days": 5, "min_pct": 9.8},
    },
    # 可以在此继续添加更多规则，例如：
    # {"id": "rule_002", "name": "换手率筛选", "type": "filter", ...},
    # {"id": "rule_003", "name": "均线多头排列", "type": "score", ...},
]


def _tool_get_user_rules() -> str:
    """获取用户自定义筛选规则列表"""
    return json.dumps(USER_RULES, ensure_ascii=False, indent=2)


def _tool_check_recent_limit_up(ts_codes: str, lookback_days: int = 5) -> str:
    """
    检查候选股票在最近 N 个交易日内是否有涨停记录。
    涨停判断标准：pct_chg >= 9.8%（A股±10%涨跌停板，留0.2%容差）。
    创业板/科创板 20% 涨停代码（300/301/688开头）改用 >= 19.8%。
    """
    import sqlite3
    codes = [c.strip() for c in ts_codes.split(",") if c.strip()]
    if not codes:
        return json.dumps({"error": "请提供股票代码列表，逗号分隔"}, ensure_ascii=False)

    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        result = {"checked": len(codes), "has_limit_up": [], "no_limit_up": [], "detail": []}
        for code in codes:
            # 判断涨跌停板幅度
            if code.startswith(("300", "301", "688")):
                threshold = 19.8
            else:
                threshold = 9.8

            cur.execute(
                "SELECT trade_date, close, open, high, low, pct_chg, vol "
                "FROM stock_daily WHERE ts_code=? ORDER BY trade_date DESC LIMIT ?",
                (code, lookback_days)
            )
            rows = cur.fetchall()
            limit_days = []
            for r in rows:
                if r[5] is not None and float(r[5]) >= threshold:
                    # 排除一字板（开盘即涨停，全天无交易机会）
                    is_one_word = (r[1] == r[3] and r[1] == r[2] and r[6] and float(r[6]) < 100000)
                    limit_days.append({
                        "date": r[0],
                        "close": r[1],
                        "pct_chg": r[5],
                        "is_one_word": is_one_word,
                    })

            if limit_days:
                result["has_limit_up"].append(code)
                result["detail"].append({
                    "ts_code": code,
                    "status": "pass",
                    "limit_up_count": len(limit_days),
                    "limit_up_dates": limit_days,
                })
            else:
                result["no_limit_up"].append(code)
                result["detail"].append({
                    "ts_code": code,
                    "status": "fail",
                    "reason": f"近{lookback_days}日无涨停记录",
                })
        conn.close()
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


# ═══════════════════════════════════════════════════════════════
# 工具函数
# ═══════════════════════════════════════════════════════════════

def _load_delivery_data() -> pd.DataFrame:
    """加载交割单数据"""
    df = pd.read_excel(_DELIVERY_PATH)
    df = df.dropna(subset=["委托日期"])
    df["委托日期"] = df["委托日期"].apply(lambda x: str(int(x)))
    return df


def _get_all_trading_dates() -> list:
    """获取交割单中的所有唯一交易日期（升序）"""
    df = _load_delivery_data()
    return sorted(df["委托日期"].unique().tolist())


def _get_delivery_by_date(date: str) -> pd.DataFrame:
    """获取指定日期的交割单记录"""
    df = _load_delivery_data()
    return df[df["委托日期"] == date].copy()


def _get_delivery_by_date_range(start_date: str, end_date: str) -> pd.DataFrame:
    """获取日期范围内的交割单记录"""
    df = _load_delivery_data()
    return df[(df["委托日期"] >= start_date) & (df["委托日期"] <= end_date)].copy()


def _match_trades(start_date: str, end_date: str) -> list:
    """
    匹配一段时间内的完整交易操作（买入→卖出配对，FIFO）。
    
    返回列表，每项为一个完整操作：
    {
        "stock_name": "股票名称",
        "ts_code": "000001.SZ",
        "market": "深圳A股",
        "buy_date": "20240103",
        "buy_time": "09:30:00",
        "buy_price": 10.50,
        "buy_volume": 1000,
        "buy_amount": 10500.0,
        "sell_date": "20240105",
        "sell_time": "14:00:00",
        "sell_price": 11.20,
        "sell_volume": 1000,
        "sell_amount": 11200.0,
        "profit": 700.0,
        "profit_pct": 6.67,
        "hold_days": 2,
        "matched_volume": 1000,
        "remaining_buy": 0,       # 本次买入未配对数量
        "remaining_sell": 0,      # 本次卖出未配对数量
        "buy_reason_hint": "",    # 留空，供 Agent 填写
        "sell_reason_hint": ""    # 留空，供 Agent 填写
    }
    """
    df = _get_delivery_by_date_range(start_date, end_date)
    if df.empty:
        return []

    # 只保留买卖成交记录
    valid = df[df["操作类型"].isin(["买", "卖"])].copy()
    if valid.empty:
        return []

    valid["ts_code"] = valid.apply(lambda r: _normalize_code(r["证券代码"], r["交易市场"]), axis=1)
    valid = valid.sort_values(["ts_code", "委托日期", "委托时间"])

    matched_trades = []

    for ts_code, group in valid.groupby("ts_code"):
        # 按时间排序，FIFO 配对
        buys = []   # 待配对的买入队列: [(date, time, price, volume, row_index), ...]
        sells = []  # 卖出队列: [(date, time, price, volume, row_index), ...]

        for _, row in group.iterrows():
            op = row["操作类型"]
            vol = int(row["成交数量"])
            price = float(row["成交均价"])
            # 跳过价格为0或数量为0的记录（如申购中签、送股等特殊操作）
            if price <= 0 or vol <= 0:
                continue
            date = row["委托日期"]
            tm = str(row.get("委托时间", ""))
            name = str(row["证券名称"])
            market = str(row.get("交易市场", ""))

            if op == "买":
                buys.append((date, tm, price, vol, name, market, row.name))
            elif op == "卖":
                sells.append((date, tm, price, vol, name, market, row.name))

        # FIFO 匹配
        buy_idx = 0
        sell_idx = 0
        while buy_idx < len(buys) and sell_idx < len(sells):
            b_date, b_time, b_price, b_vol, b_name, b_market, b_row = buys[buy_idx]
            s_date, s_time, s_price, s_vol, s_name, s_market, s_row = sells[sell_idx]

            # 卖出日期必须 >= 买入日期
            if s_date < b_date:
                sell_idx += 1
                continue

            match_vol = min(b_vol, s_vol)
            buy_amount = round(b_price * match_vol, 2)
            sell_amount = round(s_price * match_vol, 2)
            profit = round(sell_amount - buy_amount, 2)
            profit_pct = round((s_price - b_price) / b_price * 100, 2) if b_price > 0 else 0

            hold_days = (datetime.strptime(s_date, "%Y%m%d") - datetime.strptime(b_date, "%Y%m%d")).days

            matched_trades.append({
                "stock_name": b_name,
                "ts_code": ts_code,
                "market": b_market,
                "buy_date": b_date,
                "buy_time": b_time,
                "buy_price": b_price,
                "buy_volume": match_vol,
                "buy_amount": buy_amount,
                "sell_date": s_date,
                "sell_time": s_time,
                "sell_price": s_price,
                "sell_volume": match_vol,
                "sell_amount": sell_amount,
                "profit": profit,
                "profit_pct": profit_pct,
                "hold_days": hold_days,
                "remaining_buy": b_vol - match_vol,
                "remaining_sell": s_vol - match_vol,
            })

            # 更新队列
            buys[buy_idx] = (b_date, b_time, b_price, b_vol - match_vol, b_name, b_market, b_row)
            sells[sell_idx] = (s_date, s_time, s_price, s_vol - match_vol, s_name, s_market, s_row)

            if buys[buy_idx][3] == 0:
                buy_idx += 1
            if sells[sell_idx][3] == 0:
                sell_idx += 1

    # 按买入日期排序
    matched_trades.sort(key=lambda t: (t["buy_date"], t["buy_time"]))
    return matched_trades


def _normalize_code(code: str, market: str) -> str:
    """将证券代码和交易市场标准化为 Tushare 格式（如 000001.SZ）"""
    code = str(int(float(code))).zfill(6)
    if "上海" in str(market):
        return f"{code}.SH"
    elif "深圳" in str(market):
        return f"{code}.SZ"
    elif "北京" in str(market):
        return f"{code}.BJ"
    return code


# ── 读取数据库的股票行情 ──────────────────────────────────

def _read_stock_daily_from_db(codes: list, start_date: str, end_date: str) -> pd.DataFrame:
    """
    从 SQLite 读取指定股票在日期范围内的日线行情。
    返回 DataFrame，含 ts_code, trade_date, open, high, low, close, vol 等字段，若无数据返回空 DataFrame。
    """
    import sqlite3
    try:
        conn = sqlite3.connect(_DB_PATH)
        placeholders = ",".join(["?" for _ in codes])
        sql = f"""
            SELECT * FROM stock_daily
            WHERE ts_code IN ({placeholders})
              AND trade_date >= ?
              AND trade_date <= ?
            ORDER BY ts_code, trade_date
        """
        params = codes + [start_date, end_date]
        df = pd.read_sql_query(sql, conn, params=params)
        conn.close()
        return df
    except Exception as e:
        logger.warning(f"读取 stock_daily 失败: {e}")
        return pd.DataFrame()


def _read_index_daily_from_db(codes: list, start_date: str, end_date: str) -> pd.DataFrame:
    """从 SQLite 读取指数日线行情"""
    import sqlite3
    try:
        conn = sqlite3.connect(_DB_PATH)
        placeholders = ",".join(["?" for _ in codes])
        sql = f"""
            SELECT * FROM index_daily
            WHERE ts_code IN ({placeholders})
              AND trade_date >= ?
              AND trade_date <= ?
            ORDER BY ts_code, trade_date
        """
        params = codes + [start_date, end_date]
        df = pd.read_sql_query(sql, conn, params=params)
        conn.close()
        return df
    except Exception as e:
        logger.warning(f"读取 index_daily 失败: {e}")
        return pd.DataFrame()


# ═══════════════════════════════════════════════════════════════
# Agent 工具函数（供 LLM Agent 调用）
# ═══════════════════════════════════════════════════════════════

# 当前正在处理的日期上下文（由主循环设置）
_current_date: str = ""
_current_delivery_df: Optional[pd.DataFrame] = None
_current_philosophy: dict = {}


def tool_get_current_context() -> str:
    """
    获取当前复盘日期和该日的交割单数据概览。
    返回 JSON 字符串，包含：
      - date: 当前复盘日期
      - delivery_summary: 当日交易摘要（含买入/卖出列表，每笔的价格数量等）
      - stock_codes: 涉及的股票代码列表（Tushare 格式）
    """
    global _current_date, _current_delivery_df
    if _current_delivery_df is None or _current_delivery_df.empty:
        return json.dumps({"error": "当前无交割单数据", "date": _current_date}, ensure_ascii=False)

    df = _current_delivery_df
    # 只保留成交的记录（排除撤单）
    valid = df[df["操作类型"].isin(["买", "卖"])].copy()
    
    # 给每行生成 Tushare 代码
    valid["ts_code"] = valid.apply(lambda r: _normalize_code(r["证券代码"], r["交易市场"]), axis=1)
    
    buys = valid[valid["操作类型"] == "买"]
    sells = valid[valid["操作类型"] == "卖"]

    def _make_summary(rows):
        result = []
        for _, r in rows.iterrows():
            result.append({
                "证券名称": str(r["证券名称"]),
                "证券代码": r["ts_code"],
                "操作类型": r["操作类型"],
                "成交数量": int(r["成交数量"]),
                "成交均价": float(r["成交均价"]),
                "成交金额": round(int(r["成交数量"]) * float(r["成交均价"]), 2),
                "委托时间": str(r["委托时间"]),
            })
        return result

    return json.dumps({
        "date": _current_date,
        "buy_count": len(buys),
        "sell_count": len(sells),
        "buys": _make_summary(buys),
        "sells": _make_summary(sells),
        "stock_codes": valid["ts_code"].unique().tolist(),
        "stock_names": valid["证券名称"].unique().tolist(),
    }, ensure_ascii=False, indent=2)


def tool_get_recent_delivery(days: int = 5) -> str:
    """
    获取当前日期之前 N 个自然日的交割单交易概览（用于了解持仓和近期操作节奏）。
    
    参数:
        days: 向前查看的自然日数（默认5天）
    
    返回:
        JSON，包含日期范围内各日交易摘要
    """
    global _current_date
    end_dt = datetime.strptime(_current_date, "%Y%m%d")
    start_dt = end_dt - timedelta(days=days)
    start_date = start_dt.strftime("%Y%m%d")
    end_date = end_dt.strftime("%Y%m%d")

    df = _get_delivery_by_date_range(start_date, end_date)
    if df.empty:
        return json.dumps({"message": f"日期范围 {start_date}~{end_date} 内无交割单记录"}, ensure_ascii=False)

    valid = df[df["操作类型"].isin(["买", "卖"])].copy()
    valid["ts_code"] = valid.apply(lambda r: _normalize_code(r["证券代码"], r["交易市场"]), axis=1)

    dates_summary = {}
    for date, group in valid.groupby("委托日期"):
        buys = group[group["操作类型"] == "买"]
        sells = group[group["操作类型"] == "卖"]
        dates_summary[date] = {
            "买入": [f"{r['证券名称']}({r['ts_code']}) {int(r['成交数量'])}股 @{float(r['成交均价']):.2f}" 
                     for _, r in buys.iterrows()],
            "卖出": [f"{r['证券名称']}({r['ts_code']}) {int(r['成交数量'])}股 @{float(r['成交均价']):.2f}" 
                     for _, r in sells.iterrows()],
        }

    return json.dumps(dates_summary, ensure_ascii=False, indent=2)


def tool_get_stock_market_data(codes: str, start_date: str, end_date: str) -> str:
    """
    从数据库读取指定股票在日期范围内的日线行情数据。
    
    参数:
        codes: 股票代码列表，逗号分隔，格式如 "000001.SZ,600000.SH"
        start_date: 起始日期（YYYYMMDD）
        end_date: 结束日期（YYYYMMDD）
    
    返回:
        JSON，含各股票的行情数据（date, open, high, low, close, pct_chg 等）
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return json.dumps({"error": "未提供有效的股票代码"}, ensure_ascii=False)

    df = _read_stock_daily_from_db(code_list, start_date, end_date)
    if df.empty:
        return json.dumps({"message": f"数据库中没有 {code_list} 在 {start_date}~{end_date} 的行情数据"}, ensure_ascii=False)

    result = {}
    for ts_code, group in df.groupby("ts_code"):
        records = []
        for _, row in group.sort_values("trade_date").iterrows():
            records.append({
                "trade_date": str(row["trade_date"]),
                "open": float(row.get("open", 0)),
                "high": float(row.get("high", 0)),
                "low": float(row.get("low", 0)),
                "close": float(row.get("close", 0)),
                "pct_chg": float(row.get("pct_chg", 0)) if row.get("pct_chg") is not None else None,
                "vol": float(row.get("vol", 0)) if row.get("vol") is not None else None,
                "amount": float(row.get("amount", 0)) if row.get("amount") is not None else None,
            })
        result[ts_code] = records

    return json.dumps(result, ensure_ascii=False, indent=2)


def tool_get_index_market_data(codes: str, start_date: str, end_date: str) -> str:
    """
    从数据库读取大盘指数在日期范围内的日线行情数据。
    
    参数:
        codes: 指数代码列表，逗号分隔，如 "000001.SH,399001.SZ"
        start_date: 起始日期（YYYYMMDD）
        end_date: 结束日期（YYYYMMDD）
    
    返回:
        JSON，含各指数的行情数据
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return json.dumps({"error": "未提供有效指数代码"}, ensure_ascii=False)

    df = _read_index_daily_from_db(code_list, start_date, end_date)
    if df.empty:
        return json.dumps({"message": f"数据库中没有 {code_list} 在 {start_date}~{end_date} 的指数行情数据"}, ensure_ascii=False)

    result = {}
    for ts_code, group in df.groupby("ts_code"):
        records = []
        for _, row in group.sort_values("trade_date").iterrows():
            records.append({
                "trade_date": str(row["trade_date"]),
                "open": float(row.get("open", 0)),
                "high": float(row.get("high", 0)),
                "low": float(row.get("low", 0)),
                "close": float(row.get("close", 0)),
                "pct_chg": float(row.get("pct_chg", 0)) if row.get("pct_chg") is not None else None,
                "vol": float(row.get("vol", 0)) if row.get("vol") is not None else None,
            })
        result[ts_code] = records

    return json.dumps(result, ensure_ascii=False, indent=2)


def tool_get_trading_philosophy() -> str:
    """
    获取当前的交易哲学（截止到上一个复盘日的累积经验）。
    返回 JSON 格式的交易哲学。
    """
    global _current_philosophy
    return json.dumps(_current_philosophy.get("philosophy", {}), ensure_ascii=False, indent=2)


def tool_save_daily_review(date: str, review_json: str) -> str:
    """
    保存某一日的复盘结果。Agent 应在完成分析后调用此函数保存结果。

    参数:
        date: 复盘日期（YYYYMMDD）
        review_json: JSON 字符串，格式为:
            {
                "date": "20240103",
                "market_environment": "当日大盘环境描述",
                "news_context": "相关新闻舆情分析",
                "delivery_analysis": "交割单操作分析总结",
                "decision_rationale": "决策依据和逻辑分析",
                "lessons": "当日经验教训",
                "trading_philosophy_update": { "核心理念": "...", "选股原则": [...], ... }
            }
    
    返回:
        保存结果
    """
    try:
        review = json.loads(review_json)
        date_dir = os.path.join(_RESULT_DIR, "daily")
        os.makedirs(date_dir, exist_ok=True)
        filepath = os.path.join(date_dir, f"{date}.json")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(review, f, ensure_ascii=False, indent=2)
        return json.dumps({"success": True, "path": filepath}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


# ═══════════════════════════════════════════════════════════════
# 新闻搜索工具（严格遵守日期约束：新闻日期 ≤ 复盘日期）
# ═══════════════════════════════════════════════════════════════

# 新闻搜索结果缓存（避免重复搜索）
_NEWS_CACHE: dict = {}


def _parse_news_date(date_str: str) -> Optional[str]:
    """从各种日期格式中提取 YYYYMMDD"""
    if not date_str:
        return None
    date_str = date_str.strip()
    # 尝试常见格式
    formats = [
        "%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日",
        "%d %b %Y", "%b %d, %Y", "%B %d, %Y",
        "%Y%m%d",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.strftime("%Y%m%d")
        except ValueError:
            continue
    # 尝试提取 8 位数字
    m = re.search(r"(\d{4})\D?(\d{2})\D?(\d{2})", date_str)
    if m:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    return None


def _search_ddg(keywords: str, max_results: int = 10) -> list:
    """
    多层次搜索新闻：
    方案1→duckduckgo_search库, 方案2→DDG API, 方案3→DDG HTML, 方案4→Bing
    """
    results = []

    # 方案1：使用 duckduckgo_search 库
    try:
        from duckduckgo_search import DDGS
        with DDGS(timeout=5) as ddgs:
            for r in ddgs.text(f"{keywords} 新闻", max_results=max_results):
                results.append({
                    "title": r.get("title", ""),
                    "snippet": r.get("body", ""),
                    "url": r.get("href", ""),
                    "date": r.get("date", ""),
                })
        if results:
            return results
    except ImportError:
        pass
    except Exception as e:
        logger.debug(f"duckduckgo_search 库搜索失败: {e}")

    # 方案2：使用 DuckDuckGo Instant Answer API
    try:
        url = "https://api.duckduckgo.com/"
        params = {"q": f"{keywords} news", "format": "json", "no_html": 1, "skip_disambig": 1}
        resp = requests.get(url, params=params, timeout=5)
        data = resp.json()
        for topic in data.get("RelatedTopics", [])[:max_results]:
            text = topic.get("Text", "")
            first_url = topic.get("FirstURL", "")
            if text:
                results.append({
                    "title": text[:100], "snippet": text, "url": first_url, "date": "",
                })
        if results:
            return results
    except Exception as e:
        pass  # 静默失败，继续下一个方案

    # 方案3：使用 DuckDuckGo HTML 搜索
    try:
        url = "https://html.duckduckgo.com/html/"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        resp = requests.post(url, data={"q": f"{keywords} 新闻"}, headers=headers, timeout=5)
        for m in re.finditer(
            r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>([^<]*)</a>.*?<a[^>]*class="result__snippet"[^>]*>([^<]*)</a>',
            resp.text, re.DOTALL
        ):
            results.append({
                "title": m.group(2).strip(), "snippet": m.group(3).strip(),
                "url": m.group(1).strip(), "date": "",
            })
            if len(results) >= max_results:
                break
    except Exception as e:
        pass  # 静默失败，继续下一个方案

    if results:
        return results

    # 方案4：使用 Bing 搜索（国内网络更友好）
    try:
        bing_url = "https://www.bing.com/search"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        resp = requests.get(bing_url, params={"q": f"{keywords} 新闻", "count": max_results}, headers=headers, timeout=8)
        # 提取搜索结果
        for m in re.finditer(r'<li class="b_algo"[^>]*>.*?<h2[^>]*>.*?<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?<p[^>]*>(.*?)</p>', resp.text, re.DOTALL | re.IGNORECASE):
            results.append({
                "title": re.sub(r'<[^>]+>', '', m.group(2)).strip(),
                "snippet": re.sub(r'<[^>]+>', '', m.group(3)).strip(),
                "url": m.group(1).strip(),
                "date": "",
            })
            if len(results) >= max_results:
                break
    except Exception as e:
        logger.debug(f"Bing 搜索失败: {e}")

    return results


def tool_search_news(stock_names: str, keywords: str, review_date: str) -> str:
    """
    【关键工具】搜索与复盘股票相关的历史新闻舆情。
    
    ⚠️ 重要约束：搜索到的新闻日期必须 ≤ review_date（复盘日期）。
    复盘只能依据当时已发生的新闻，不能使用未来信息。请严格过滤掉任何日期晚于 review_date 的新闻。

    参数:
        stock_names: 股票名称列表，逗号分隔，如 "实丰文化,宝塔实业"
        keywords: 搜索关键词，如 "实丰文化 涨停 热点 新闻"
        review_date: 复盘日期（YYYYMMDD），所有新闻必须不晚于该日期
    
    返回:
        JSON，包含符合条件的新闻列表，每条含 title、snippet、url、date。
        如果新闻日期无法确定，会标注 "date_unknown" 并保留该条供人工判断。
    """
    # 检查缓存
    cache_key = f"{stock_names}|{keywords}"
    if cache_key in _NEWS_CACHE:
        cached = _NEWS_CACHE[cache_key]
        # 过滤出日期不晚于 review_date 的
        filtered = [n for n in cached if not n.get("date") or n["date"] <= review_date]
        return json.dumps({
            "search_query": keywords,
            "review_date": review_date,
            "constraint": f"所有新闻日期 <= {review_date}",
            "total_found": len(cached),
            "valid_count": len(filtered),
            "excluded_future": len(cached) - len(filtered),
            "articles": filtered,
        }, ensure_ascii=False, indent=2)

    # 执行搜索
    review_dt = datetime.strptime(review_date, "%Y%m%d")
    search_query = f"{stock_names} {keywords}"
    
    articles = _search_ddg(search_query, max_results=15)
    
    # 过滤：新闻日期必须不晚于复盘日期
    valid_articles = []
    excluded_future = 0
    date_unknown = 0

    for art in articles:
        raw_date = art.get("date", "")
        parsed_date = _parse_news_date(raw_date) if raw_date else None
        
        if parsed_date:
            if parsed_date <= review_date:
                art["date"] = parsed_date
                valid_articles.append(art)
            else:
                excluded_future += 1
                logger.debug(f"排除未来新闻: {art['title'][:50]} (日期 {parsed_date} > {review_date})")
        else:
            # 日期无法解析：保留但标注，由 Agent 判断
            art["date"] = "date_unknown"
            art["date_note"] = f"新闻日期无法确定，请根据新闻内容判断是否早于 {review_date}"
            valid_articles.append(art)
            date_unknown += 1

    # 去重（按标题相似度）
    seen = set()
    deduped = []
    for art in valid_articles:
        title_key = art["title"][:30]
        if title_key not in seen:
            seen.add(title_key)
            deduped.append(art)

    # 按日期降序排列（有明确日期的在前）
    deduped.sort(key=lambda x: (x.get("date") or "99999999"), reverse=True)

    result = {
        "search_query": search_query,
        "review_date": review_date,
        "constraint": f"所有新闻日期必须 <= {review_date}（复盘当天可用当天新闻）",
        "total_found": len(articles),
        "valid_count": len(valid_articles) - date_unknown,
        "date_unknown_count": date_unknown,
        "excluded_future_count": excluded_future,
        "articles": deduped,
    }

    # 缓存原始结果（未过滤的）
    _NEWS_CACHE[cache_key] = articles

    return json.dumps(result, ensure_ascii=False, indent=2)


def tool_search_news_multi(stock_names: str, review_date: str) -> str:
    """
    多关键词批量搜索新闻 —— 对每只股票分别搜索多种关键词组合。
    
    参数:
        stock_names: 股票名称列表，逗号分隔，如 "实丰文化,宝塔实业"
        review_date: 复盘日期（YYYYMMDD）
    
    返回:
        JSON，包含每只股票的多组搜索结果
    """
    names = [n.strip() for n in stock_names.split(",") if n.strip()]
    all_results = {}

    for name in names:
        # 为每只股票构建多组搜索关键词
        queries = [
            f"{name} 涨停 热点",
            f"{name} 公告 新闻",
            f"{name} 利好 利空",
            f"{name} 概念 题材",
        ]
        stock_results = []
        for q in queries:
            r = tool_search_news(name, q, review_date)
            stock_results.append(json.loads(r))
        all_results[name] = stock_results

    return json.dumps(all_results, ensure_ascii=False, indent=2)


# ── 阶段整体复盘工具 ──────────────────────────────────────

# 当前阶段复盘的上下文
_current_period_start: str = ""
_current_period_end: str = ""
_current_matched_trades: list = []


def tool_get_period_trade_summary() -> str:
    """
    获取当前复盘时间段内所有完整交易操作的摘要。
    
    返回 JSON，包含：
      - period: 时间段
      - total_trades: 总交易笔数
      - total_profit: 总盈亏
      - win_rate: 胜率（盈利笔数/总笔数）
      - matched_trades: 每笔完整操作的详情（股票名、买卖日期价格、盈亏、持仓天数）
      - stocks_involved: 涉及的股票列表
    """
    global _current_matched_trades
    if not _current_matched_trades:
        return json.dumps({"error": "当前无匹配的交易数据"}, ensure_ascii=False)

    trades = _current_matched_trades
    total_profit = sum(t["profit"] for t in trades)
    win_count = sum(1 for t in trades if t["profit"] > 0)
    lose_count = sum(1 for t in trades if t["profit"] < 0)
    flat_count = sum(1 for t in trades if t["profit"] == 0)
    avg_hold_days = round(sum(t["hold_days"] for t in trades) / len(trades), 1)
    max_profit = max(trades, key=lambda t: t["profit"]) if trades else None
    max_loss = min(trades, key=lambda t: t["profit"]) if trades else None

    # 按股票汇总
    stock_summary = {}
    for t in trades:
        code = t["ts_code"]
        if code not in stock_summary:
            stock_summary[code] = {"name": t["stock_name"], "trade_count": 0, "total_profit": 0, "trades": []}
        stock_summary[code]["trade_count"] += 1
        stock_summary[code]["total_profit"] += t["profit"]
        stock_summary[code]["trades"].append({
            "buy_date": t["buy_date"],
            "sell_date": t["sell_date"],
            "profit": t["profit"],
            "profit_pct": t["profit_pct"],
            "hold_days": t["hold_days"],
        })

    # 按持仓天数分组分析
    hold_groups = {}
    for t in trades:
        days = t["hold_days"]
        key = f"{days}天"
        if key not in hold_groups:
            hold_groups[key] = {"count": 0, "total_profit": 0, "win_count": 0}
        hold_groups[key]["count"] += 1
        hold_groups[key]["total_profit"] += t["profit"]
        if t["profit"] > 0:
            hold_groups[key]["win_count"] += 1

    return json.dumps({
        "period": f"{_current_period_start} ~ {_current_period_end}",
        "total_trades": len(trades),
        "total_profit": round(total_profit, 2),
        "win_count": win_count,
        "lose_count": lose_count,
        "flat_count": flat_count,
        "win_rate": f"{round(win_count / max(len(trades), 1) * 100, 1)}%",
        "avg_hold_days": avg_hold_days,
        "max_profit_trade": {
            "stock": max_profit["stock_name"],
            "buy_date": max_profit["buy_date"],
            "sell_date": max_profit["sell_date"],
            "profit": max_profit["profit"],
            "profit_pct": max_profit["profit_pct"],
        } if max_profit else None,
        "max_loss_trade": {
            "stock": max_loss["stock_name"],
            "buy_date": max_loss["buy_date"],
            "sell_date": max_loss["sell_date"],
            "profit": max_loss["profit"],
            "profit_pct": max_loss["profit_pct"],
        } if max_loss else None,
        "hold_days_analysis": hold_groups,
        "stock_summary": stock_summary,
        "matched_trades": trades,
    }, ensure_ascii=False, indent=2)


def tool_save_period_review(review_json: str) -> str:
    """
    保存阶段整体复盘结果。
    
    参数:
        review_json: JSON 字符串，格式:
            {
                "period": "20240103 ~ 20240630",
                "overall_analysis": "整体交易分析",
                "profit_analysis": "盈亏分析总结",
                "buy_reason_analysis": "买入原因总结（分类归纳各笔买入的共性逻辑）",
                "sell_reason_analysis": "卖出原因总结（分类归纳各笔卖出的共性逻辑）",
                "stock_selection_rules": ["选股规则1", "选股规则2", ...],
                "trading_rules": {
                    "买入规则": [...],
                    "卖出规则": [...],
                    "仓位管理": [...],
                    "风控规则": [...],
                },
                "best_trades": "做得最好的交易及原因",
                "worst_trades": "做得最差的交易及原因",
                "lessons": "核心经验教训",
                "matched_trades_with_analysis": [
                    {
                        "stock_name": "...",
                        "buy_date": "...",
                        "buy_price": ...,
                        "sell_date": "...",
                        "sell_price": ...,
                        "profit": ...,
                        "profit_pct": ...,
                        "hold_days": ...,
                        "buy_reason": "推测的买入原因",
                        "sell_reason": "推测的卖出原因",
                        "evaluation": "操作评价（好/一般/差）"
                    }
                ]
            }
    
    返回:
        保存结果
    """
    try:
        review = json.loads(review_json)
        period_dir = os.path.join(_RESULT_DIR, "period")
        os.makedirs(period_dir, exist_ok=True)
        period_label = f"{_current_period_start}_{_current_period_end}"
        filepath = os.path.join(period_dir, f"{period_label}.json")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(review, f, ensure_ascii=False, indent=2)
        return json.dumps({"success": True, "path": filepath}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


# ═══════════════════════════════════════════════════════════════
# Agent 定义
# ═══════════════════════════════════════════════════════════════

REVIEW_AGENT_PROMPT = """你是短线交易复盘专家。你的任务是对交割单中某一天的交易进行深度复盘分析。

## 交易者背景
这是一位短线高手，核心思路是：
- 监控新闻舆情，判断舆情的关注持续性和影响广度
- 如果舆情可持续且影响范围广，则对涉及的股票在舆情发酵期买入
- 超短线持有：中位持仓仅 1 天，均值 1.8 天，55% 的持仓仅 1 天，12% 当日买卖（T+0），90% 在 3 天内完成
- 操作风格偏向极快进快出，利用市场情绪短期爆发获利，不做长线埋伏

## 工作步骤（严格按顺序执行）

### 第1步：获取当前上下文
调用 `tool_get_current_context()` 获取当前复盘日期的交割单数据。

### 第2步：获取近期交易记录
调用 `tool_get_recent_delivery(days=5)` 了解近几天的买卖节奏，判断哪些是新开仓、哪些是平仓。

### 第3步：获取股票行情数据
根据当日涉及的股票代码，调用 `tool_get_stock_market_data(codes, start_date, end_date)` 获取这些股票在当前日期前后（至少前5天到当前日期）的日线行情。
- 重点看涨跌幅、成交量变化，判断是否与舆情事件对应

### 第4步：获取大盘指数数据
调用 `tool_get_index_market_data` 获取上证指数(000001.SH)、深证成指(399001.SZ)、创业板指(399006.SZ)在当前日期前后的行情，判断大盘整体环境。

### 第5步：获取当前交易哲学
调用 `tool_get_trading_philosophy()` 获取累积至今的交易哲学，复盘时应结合哲学中的规则进行分析。

### 第6步：搜索历史新闻舆情（关键步骤，必须执行）

**⚠️ 日期约束（极其重要！违反将导致复盘无效）：**
搜索和使用新闻时，必须严格确保所有新闻的日期 <= 复盘日期。
绝对不能使用复盘日期之后的新闻！复盘者只能看到"当时已发生"的信息。

**搜索方法：**
- 调用 `tool_search_news_multi(stock_names, review_date)` 批量搜索所有相关股票的多维度新闻
- 对重点股票可追加调用 `tool_search_news(stock_names, keywords, review_date)` 
- review_date 参数必须传入当前复盘日期

**分析维度：**
结合搜索到的新闻和你的内部知识（2024年A股市场事件），分析：
- 舆情事件的性质和影响力（政策、行业、公司层面）
- 舆情的持续性和扩散程度（是否够持续够广，符合交易者选股标准）
- 交易者的买入时机是否合理（是否在舆情发酵早期介入）
- 卖出时机是否合理（是否在舆情热度高峰或刚开始消退时果断卖出，符合超短线1-2天的节奏）
- 对于 date_unknown 的新闻：根据内容判断日期，宁可丢弃也不要使用未来的信息

### 第7步：综合分析
综合以上所有信息，完成分析：
1. **市场环境**：当日大盘走势、板块轮动情况
2. **决策依据**：买入/卖出的合理性和背后逻辑
3. **舆情匹配度**：操作与新闻舆情的关联程度和时机把握
4. **操作评价**：买卖时机、仓位、选股的具体评价
5. **经验教训**：从当日操作中可以总结的经验

### 第8步：更新交易哲学
根据当日的分析，对交易哲学进行补充和更新。只添加新的、有充分依据的规则，不重复已有规则。

### 第9步：保存结果
调用 `tool_save_daily_review` 保存复盘结果。review_json 格式如下：
```json
{
  "date": "日期",
  "market_environment": "大盘环境描述（一段话）",
  "news_context": "新闻舆情分析（一段话，必须标注新闻来源和日期，说明当日及近期相关的热点事件、政策、题材）",
  "delivery_analysis": "交割单操作分析（逐条分析买入和卖出操作）",
  "decision_rationale": "决策依据总结（交易者的买卖逻辑推理）",
  "lessons": "当日经验教训",
  "trading_philosophy_update": {
    "选股原则": ["新增或更新的选股原则"],
    "买入规则": ["新增或更新的买入规则"],
    "卖出规则": ["新增或更新的卖出规则"],
    "仓位管理": ["新增或更新的仓位管理规则"],
    "风控规则": ["新增或更新的风控规则"],
    "市场环境判断": ["新增或更新的市场环境判断规则"],
    "经验教训": ["值得记录的经验教训"]
  }
}
```
"""

review_agent = Agent(
    name="交割单复盘专家",
    model=llm,
    tools=[
        tool_get_current_context,
        tool_get_recent_delivery,
        tool_get_stock_market_data,
        tool_get_index_market_data,
        tool_get_trading_philosophy,
        tool_search_news,
        tool_search_news_multi,
        tool_save_daily_review,
    ],
    description="对交割单每日交易进行深度复盘，分析决策依据，总结交易哲学",
    instructions=REVIEW_AGENT_PROMPT,
    markdown=True,
)


# ── 阶段整体复盘 Agent ──────────────────────────────────────

PERIOD_REVIEW_AGENT_PROMPT = """你是阶段交易复盘专家。你的任务是对一段时间内的交割单进行整体复盘，不逐日分析，而是从整体视角审视完整交易操作。

## 交易者背景
这是一位短线高手，核心思路是：
- 监控新闻舆情，判断舆情的关注持续性和影响广度
- 如果舆情可持续且影响范围广，则对涉及的股票在舆情发酵期买入
- 超短线持有：中位持仓仅 1 天，均值 1.8 天，55% 持仓 1 天，12% 当日买卖（T+0），90% 在 3 天内
- 操作风格偏向极快进快出，利用市场情绪短期爆发获利，不做长线埋伏

## 工作步骤（严格按顺序执行）

### 第1步：获取匹配的交易数据
调用 `tool_get_period_trade_summary()` 获取时间段内所有完整买入→卖出配对操作。
这些数据已经帮你配好了每笔交易的买卖日期、价格、盈亏和持仓天数。

### 第2步：获取大盘环境数据
根据时间段，调用 `tool_get_index_market_data` 获取上证指数(000001.SH)、深证成指(399001.SZ)、创业板指(399006.SZ)在整个时间段内的行情，判断这个阶段的大盘整体环境是牛市、熊市还是震荡市。

### 第3步：搜索新闻舆情（按交易分批搜索）
**⚠️ 日期约束（极其重要！）：** 搜索新闻时，对每笔交易的 review_date 参数必须用该笔交易的**买入日期**（搜索买入依据时）和**卖出日期**（搜索卖出依据时），绝对不能使用未来的日期。

对每笔重要交易（盈利>5%或亏损>3%），调用 `tool_search_news(stock_names, keywords, review_date)` 搜索：
- 买入原因：用买入日期搜索该股票的新闻、公告、题材
- 卖出原因：用卖出日期搜索该股票的新闻、公告、题材

不用对所有交易逐一搜索，重点搜索盈亏额度大或反复操作的股票。

### 第4步：分析每笔交易
结合行情数据、新闻搜索结果和你的内部知识，逐笔分析：
1. **买入逻辑**：买入当天有什么新闻/题材支撑？是否符合交易者的选股风格？
2. **卖出逻辑**：为什么在这个时点卖出？是止盈、止损还是舆情消退？
3. **操作评价**：这笔操作好在哪里/差在哪里？买卖时机是否合理？

### 第5步：整体统计分析
- 盈亏分布：盈利/亏损/持平各多少，整体盈亏多少
- 持仓天数分布：不同持仓天数的胜率和盈亏情况
- 哪些股票贡献最大盈利，哪些贡献最大亏损
- 是否存在重复操作同一只股票的模式

### 第6步：归纳交易规则
从整体视角归纳：
1. **选股规律**：这些被交易的股票有什么共同特征（行业、市值、板)?）
2. **买入规律**：买入通常发生在什么情境？新闻发酵第几天？什么技术形态？
3. **卖出规律**：持有几天卖出？（实际中位1天、均值1.8天，55%持仓仅1天）盈利多少会卖？亏损多少会止损？是否偏好尾盘或早盘卖出？
4. **仓位规律**：单笔交易金额的规律？是否分批操作？
5. **胜率分析**：整体胜率、不同持仓天数的胜率、不同股票的胜率

### 第7步：保存结果
调用 `tool_save_period_review` 保存阶段整体复盘结果。

注意：matched_trades_with_analysis 中需要为每笔交易填写 buy_reason、sell_reason 和 evaluation 字段。
"""

period_review_agent = Agent(
    name="阶段整体复盘专家",
    model=llm,
    tools=[
        tool_get_period_trade_summary,
        tool_get_index_market_data,
        tool_get_stock_market_data,
        tool_search_news,
        tool_save_period_review,
    ],
    description="对一段时间内的完整交易操作进行整体复盘，归纳选股和交易规则",
    instructions=PERIOD_REVIEW_AGENT_PROMPT,
    markdown=True,
)


# ── 逐日复盘总结归纳 Agent ──────────────────────────────────

def tool_load_all_daily_reviews() -> str:
    """
    加载所有逐日复盘文件，提取关键信息（经验教训 + 决策依据 + 哲学更新）。
    返回精简后的 JSON，供总结归纳 Agent 分析。
    """
    daily_dir = os.path.join(_RESULT_DIR, "daily")
    if not os.path.exists(daily_dir):
        return json.dumps({"error": "daily 目录不存在"}, ensure_ascii=False)

    files = sorted([f for f in os.listdir(daily_dir) if f.endswith(".json")])
    extracted = []
    for fname in files:
        with open(os.path.join(daily_dir, fname), "r", encoding="utf-8") as f:
            r = json.load(f)
        extracted.append({
            "date": r.get("date", ""),
            "lessons": r.get("lessons", ""),
            "decision_rationale": r.get("decision_rationale", ""),
            "philosophy_update": r.get("trading_philosophy_update", {}),
        })

    return json.dumps({"total_days": len(extracted), "entries": extracted}, ensure_ascii=False, indent=2)


DAILY_SUMMARY_AGENT_PROMPT = """你是交易复盘总结提炼专家。你需要从大量逐日复盘中提炼出精简、可操作的交易规则和模式。

## 输入
调用 `tool_load_all_daily_reviews()` 获取所有逐日复盘的关键数据（经验教训、决策依据、哲学更新）。

## 要求
1. **精简至上**：每条规则一句话说清，不留废话，不重复相似规则
2. **可操作**：规则必须可以直接指导实际交易决策，避免"注意风险""关注市场"这类空话
3. **分类输出**：按以下类别归纳税：

## 输出格式（严格 JSON）
返回一个 JSON，直接作为结果保存。格式如下：

{
  "summary": {
    "总览": "一段话概括全年交易的整体特点和风格（不超过3句话）",
    "胜率模式": ["最有效的交易模式1", "最有效的交易模式2", ...],
    "亏损陷阱": ["最常见的亏损原因1", "最常见亏损原因2", ...],
    "选股法则": ["精选选股规则1", "精选选股规则2", ...],
    "买入时机法则": ["买入时机规则1", "买入时机规则2", ...],
    "卖出时机法则": ["卖出时机规则1", "卖出时机规则2", ...],
    "仓位管理法则": ["仓位管理规则1", "仓位管理规则2", ...],
    "风控铁律": ["必须遵守的风控规则1", "风控规则2", ...],
    "市场环境法则": ["判断市场环境的法则1", "市场环境法则2", ...],
    "经典案例": ["描述1-2个最具代表性的成功操作案例", ...],
    "经典教训": ["描述1-2个最具教育意义的失败操作案例", ...],
    "生存法则": ["交易者最终极的核心生存法则，不超过5条", ...]
  }
}

注意：
- 每条规则 ≤ 25字，用最少的字说清
- 每类最多8条
- 去掉相互矛盾的规则，保留出现频率最高的
- 如果多条规则表达同一意思，合并为一条最精炼的表述
"""

daily_summary_agent = Agent(
    name="复盘总结提炼专家",
    model=llm,
    tools=[tool_load_all_daily_reviews],
    description="从大量逐日复盘数据中提炼精简可操作的交易规则",
    instructions=DAILY_SUMMARY_AGENT_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# 预测股票池 —— 基于交易规则 + 最新新闻筛选打分
# ═══════════════════════════════════════════════════════════════

def _tool_get_trading_rules() -> str:
    """加载交易法则精炼结果"""
    path = os.path.join(_RESULT_DIR, "daily_summary_llm.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        ss = data.get("summary", data)
        # 只取法则部分，去掉冗长的案例
        keys = ["总览", "胜率最高的交易模式", "常见亏损陷阱", "选股法则",
                "买入时机法则", "卖出时机法则", "仓位管理法则", "风控铁律",
                "市场环境判断法则", "终极生存法则"]
        compact = {}
        for k in keys:
            val = ss.get(k, ss.get(k.replace("最高的交易模式", "模式").replace(
                "判断法则", "法则").replace("常见", "").replace("法则", ""), []))
            if val:
                compact[k] = val
        return json.dumps(compact, ensure_ascii=False, indent=2)
    return json.dumps({"error": "交易法则文件不存在，请先生成"}, ensure_ascii=False)


def _tool_get_stocks_by_industry(industry_keyword: str) -> str:
    """按行业关键词模糊搜索 stock_basic 表中的股票"""
    import sqlite3
    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT ts_code, name, industry, area, list_status FROM stock_basic "
            "WHERE industry LIKE ? AND list_status='L' LIMIT 100",
            (f"%{industry_keyword}%",)
        )
        rows = cur.fetchall()
        conn.close()
        result = [{"ts_code": r[0], "name": r[1], "industry": r[2], "area": r[3]} for r in rows]
        return json.dumps({"count": len(result), "stocks": result}, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _tool_get_stocks_by_name(name_keyword: str) -> str:
    """按股票名称或拼音关键词搜索 stock_basic 表中的股票"""
    import sqlite3
    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        pattern = f"%{name_keyword}%"
        cur.execute(
            "SELECT ts_code, name, industry, area, list_status FROM stock_basic "
            "WHERE (name LIKE ? OR cnspell LIKE ?) AND list_status='L' LIMIT 50",
            (pattern, pattern)
        )
        rows = cur.fetchall()
        conn.close()
        result = [{"ts_code": r[0], "name": r[1], "industry": r[2], "area": r[3]} for r in rows]
        return json.dumps({"count": len(result), "stocks": result}, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _tool_search_hot_topics(days: int = 2) -> str:
    """搜索最近 N 天内的 A 股热门话题 / 热点新闻"""
    queries = [
        "A股 热点 涨停 题材 最新",
        "A股 政策利好 板块 最新",
        "A股 概念股 爆发 最新",
        "A股 资金流入 主力 最新",
        "A股 明日涨停 预测 热点",
    ]
    all_results = []
    for q in queries:
        articles = _search_ddg(q, max_results=5)
        for a in articles:
            if a.get("title") and a.get("snippet"):
                all_results.append({
                    "title": a["title"],
                    "snippet": a["snippet"],
                    "url": a.get("url", ""),
                    "date": a.get("date", ""),
                })

    # 去重
    seen = set()
    deduped = []
    for a in all_results:
        key = a["title"][:40]
        if key not in seen:
            seen.add(key)
            deduped.append(a)

    return json.dumps({
        "search_day_range": days,
        "total_articles": len(deduped),
        "articles": deduped[:30],
        "search_note": "" if deduped else (
            "⚠️ 实时新闻搜索未返回结果（网络受限）。"
            "请依据你自己的知识库中关于最近2天A股市场的最新事件来推断当前热点，"
            "包括：政策发布、行业动态、公司公告、资金流向等。直接在分析中标注「基于模型知识推断」。"
        ),
    }, ensure_ascii=False, indent=2)


def _tool_get_stock_recent_data(ts_codes: str) -> str:
    """获取候选股票最近10天量价数据，重点标注最新交易日和趋势变化"""
    import sqlite3
    codes = [c.strip() for c in ts_codes.split(",") if c.strip()]
    if not codes:
        return json.dumps({"error": "请提供股票代码列表，逗号分隔"}, ensure_ascii=False)

    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        result = {}
        for code in codes:
            cur.execute(
                "SELECT trade_date, open, high, low, close, vol, amount, pct_chg, turnover_rate "
                "FROM stock_daily WHERE ts_code=? ORDER BY trade_date DESC LIMIT 10",
                (code,)
            )
            rows = cur.fetchall()
            if not rows:
                result[code] = {"error": "无数据", "最新数据日期": None}
                continue

            r0 = rows[0]
            # ── 最新日重点数据 ──
            info = {
                "最新数据日期": r0[0],
                "最新日": {
                    "date": r0[0], "open": r0[1], "high": r0[2], "low": r0[3],
                    "close": r0[4], "vol": r0[5], "amount": r0[6],
                    "pct_chg": r0[7], "turnover_rate": r0[8],
                },
            }

            # ── 趋势变化检测 ──
            changes = []
            # 方向转折
            prev_2_pct = [r[7] for r in rows[1:3] if r[7] is not None]
            if r0[7] is not None and prev_2_pct:
                if all(p < 0 for p in prev_2_pct) and r0[7] > 0:
                    changes.append(f"方向转折：此前2日连跌，{r0[0]} 止跌转涨 +{r0[7]:.2f}%")
                elif all(p > 0 for p in prev_2_pct) and r0[7] < 0:
                    changes.append(f"方向转折：此前2日连涨，{r0[0]} 掉头下跌 {r0[7]:.2f}%")
            # 量能突变
            prev_vols = [r[5] for r in rows[1:6] if r[5]]
            if prev_vols and r0[5]:
                avg_vol = sum(prev_vols) / len(prev_vols)
                ratio = r0[5] / avg_vol if avg_vol > 0 else 1
                if ratio > 1.5:
                    changes.append(f"量能突变：{r0[0]} 成交量放大至前5日均量 {ratio:.1f} 倍")
                elif ratio < 0.5:
                    changes.append(f"量能萎缩：{r0[0]} 成交量萎缩至前5日均量 {ratio:.1f} 倍")
            # 换手率异常
            if r0[8] is not None:
                if r0[8] > 15:
                    changes.append(f"换手率异常：{r0[0]} 换手率 {r0[8]:.1f}%（>15%，警惕出货）")
                elif r0[8] < 1:
                    changes.append(f"换手率极低：{r0[0]} 换手率 {r0[8]:.1f}%（筹码高度锁定）")

            if changes:
                info["⚠️最新日变化"] = changes

            # ── 近10日走势 ──
            info["近10日走势"] = []
            for r in rows:
                chg_str = f"{r[7]:+.2f}%" if r[7] is not None else "--"
                entry = {
                    "date": r[0], "close": r[4], "pct_chg": chg_str,
                    "vol": r[5], "turnover_rate": r[8],
                }
                if r == r0:
                    entry["_marker"] = "← 最新"
                info["近10日走势"].append(entry)

            # ── 10日统计 ──
            closes = [r[4] for r in rows if r[4]]
            if closes:
                info["10日统计"] = {
                    "最高价": max(closes), "最低价": min(closes),
                    "10日涨跌幅": f"{round((closes[0] - closes[-1]) / closes[-1] * 100, 2):+.2f}%",
                }

            result[code] = info

        conn.close()
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _tool_get_market_state() -> str:
    """获取大盘指数最近10天走势（上证、深证、创业板），用于判断市场整体环境"""
    import sqlite3
    indices = ["000001.SH", "399001.SZ", "399006.SZ"]
    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        result = {}
        for idx in indices:
            cur.execute(
                "SELECT trade_date, open, high, low, close, vol, pct_chg "
                "FROM index_daily WHERE ts_code=? ORDER BY trade_date DESC LIMIT 10",
                (idx,)
            )
            rows = cur.fetchall()
            if rows:
                result[idx] = [{
                    "date": int(r[0]), "open": r[1], "high": r[2], "low": r[3],
                    "close": r[4], "vol": r[5], "pct_chg": r[6],
                } for r in rows]
            else:
                cur.execute(
                    "SELECT trade_date, open, high, low, close, vol, pct_chg "
                    "FROM stock_daily WHERE ts_code=? ORDER BY trade_date DESC LIMIT 10",
                    (idx,)
                )
                rows = cur.fetchall()
                result[idx] = [{
                    "date": int(r[0]), "open": r[1], "high": r[2], "low": r[3],
                    "close": r[4], "vol": r[5], "pct_chg": r[6],
                } for r in rows] if rows else []

        # 生成市场状态摘要（最新日在前）
        lines = ["=== 大盘指数分析（数据更新至最新交易日）==="]
        idx_name_map = {"000001.SH": "上证指数", "399001.SZ": "深证成指", "399006.SZ": "创业板指"}

        for idx, rows in result.items():
            idx_name = idx_name_map.get(idx, idx)
            if not rows:
                lines.append(f"\n{idx_name} ({idx}): 无数据")
                continue

            r0 = rows[0]
            first_close = rows[-1]["close"]
            last_close = r0["close"]
            trend_pct = round((last_close - first_close) / first_close * 100, 2)

            # ── 最新日数据（重点突出） ──
            lines.append(f"\n{'='*40}")
            lines.append(f"【{idx_name}】最新交易日: {r0['date']}  ← 数据日期")
            lines.append(f"  收盘: {r0['close']}  涨跌幅: {r0['pct_chg']:+.2f}%")
            lines.append(f"  最高: {r0['high']}  最低: {r0['low']}  开盘: {r0['open']}")

            # ── 趋势变化判断 ──
            vol_0 = r0["vol"]
            changes = []
            # 检测方向转折：之前连跌N天，今天涨了
            prev_pct = [r["pct_chg"] for r in rows[1:5] if r["pct_chg"] is not None]
            if r0["pct_chg"] is not None:
                if all(p < 0 for p in prev_pct[:2]) and r0["pct_chg"] > 0:
                    changes.append(f"⚠️ 趋势转折：此前连续下跌，最新日 {r0['date']} 止跌反弹 +{r0['pct_chg']:.2f}%")
                elif all(p > 0 for p in prev_pct[:2]) and r0["pct_chg"] < 0:
                    changes.append(f"⚠️ 趋势转折：此前连续上涨，最新日 {r0['date']} 掉头下跌 {r0['pct_chg']:.2f}%")
            # 检测量能异常
            if prev_pct:
                avg_vol_prev = sum(r["vol"] for r in rows[1:6] if r["vol"]) / max(1, len([r for r in rows[1:6] if r["vol"]]))
                if vol_0 and avg_vol_prev > 0:
                    vol_ratio = vol_0 / avg_vol_prev
                    if vol_ratio > 1.5:
                        changes.append(f"⚠️ 量能异动：最新日成交量放大至前5日均量的 {vol_ratio:.1f} 倍")
                    elif vol_ratio < 0.5:
                        changes.append(f"⚠️ 量能萎缩：最新日成交量仅为前5日均量的 {vol_ratio:.1f} 倍")

            for c in changes:
                lines.append(f"  >> {c}")

            # ── 10日趋势 ──
            lines.append(f"\n  10日趋势: {trend_pct:+.2f}%")
            lines.append(f"  前值(10日前收盘): {first_close}")
            lines.append(f"  ")

            # ── 最近5日明细 ──
            for r in rows[:5]:
                chg = f"{r['pct_chg']:+.2f}%" if r['pct_chg'] is not None else "--"
                marker = " ← 最新" if r is r0 else ""
                lines.append(f"  {r['date']}: 收{r['close']} ({chg}){marker}")

        conn.close()
        return "\n".join(lines)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _tool_get_after_hour_market() -> str:
    """
    获取 A 股收盘后的外围市场与期货情况：
    - 富时 A50 期货（对次日 A 股开盘方向最直接的指引）
    - 纳斯达克中国金龙指数（中概股表现，影响香港及 A 股情绪）
    - 费城半导体指数 SOX（影响 A 股半导体/芯片板块）
    - 美股三大指数收盘情况（影响全球风险偏好）

    先尝试从 index_daily 表查询，再通过网络搜索补充最新数据。
    """
    import sqlite3
    out = []

    # ── 方案1：从数据库查询已知外围指数 ──
    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT ts_code FROM index_daily "
            "WHERE ts_code LIKE '%.USI' OR ts_code LIKE '%.IX' OR ts_code LIKE '%SOX%' "
            "OR ts_code LIKE '%HXC%' OR ts_code LIKE '%XIN%' OR ts_code LIKE '%DJI%' "
            "OR ts_code LIKE '%SPX%' OR ts_code LIKE '%IXIC%' OR ts_code LIKE '%CH50%'"
        )
        found = [r[0] for r in cur.fetchall()]
        if found:
            out.append("=== 数据库中的外围指数 ===")
            for code in found:
                cur.execute(
                    "SELECT trade_date, close, pct_chg FROM index_daily "
                    "WHERE ts_code=? ORDER BY trade_date DESC LIMIT 3",
                    (code,)
                )
                rows = cur.fetchall()
                if rows:
                    out.append(f"\n{code}:")
                    for r in rows:
                        chg = f"{r[2]:+.2f}%" if r[2] is not None else "--"
                        out.append(f"  {r[0]}: 收盘 {r[1]}  涨跌 {chg}")
        conn.close()
    except Exception:
        pass

    # ── 方案2：网络搜索最新外围市场情况 ──
    out.append("\n=== 网络搜索外围市场（最新） ===")

    search_queries = [
        ("富时A50", "富时A50指数期货 最新 涨跌 今日"),
        ("费城半导体", "费城半导体指数 SOX 最新收盘 涨跌"),
        ("中国金龙指数", "纳斯达克中国金龙指数 HXC 最新 涨跌 中概股"),
        ("美股收盘", "美股三大指数 最新收盘 道琼斯 标普 纳斯达克"),
    ]

    for name, query in search_queries:
        try:
            articles = _search_ddg(query, max_results=3)
            if articles:
                out.append(f"\n【{name}】")
                a = articles[0]
                out.append(f"  {a.get('title', '')}: {a.get('snippet', '')[:200]}")
                if a.get("url"):
                    out.append(f"  链接: {a.get('url')}")
            else:
                out.append(f"\n【{name}】搜索无结果（请结合模型知识判断）")
        except Exception:
            out.append(f"\n【{name}】搜索失败（请结合模型知识判断）")

    # ── 分析指引 ──
    out.append("""

=== 分析要点（请综合考虑以下因素） ===
1. 富时A50期货涨跌 → 直接预示次日A股开盘方向（A50涨→大概率高开，跌→低开）
2. 中国金龙指数涨跌 → 反映中概股情绪，影响A股科技/互联网/新能源板块
3. 费城半导体指数涨跌 → 直接影响A股次日半导体/芯片/光刻机/封测等板块走势
4. 美股三大指数收盘 → 影响全球风险偏好和北向资金流向
5. A股期货与现货基差 → 基差扩大说明多空分歧加大

综合判断次日A股大概率走势，据此调整市场等级（A/B/C/D）和操作建议。""")

    return "\n".join(out)


def _calc_ma(closes, n):
    if len(closes) < n:
        return None
    return round(sum(closes[-n:]) / n, 3)


def _calc_rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains, losses = [], []
    for i in range(1, n + 1):
        diff = closes[-(n + 1) + i] - closes[-(n + 1) + i - 1]
        gains.append(diff if diff > 0 else 0)
        losses.append(abs(diff) if diff < 0 else 0)
    avg_gain = sum(gains) / n
    avg_loss = sum(losses) / n
    if avg_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_gain / avg_loss), 1)


def _calc_macd(closes):
    """返回 (DIF, DEA, histogram)，EMA12/EMA26/DEA9 近似计算"""
    if len(closes) < 33:
        return None, None, None
    def ema(data, n):
        k = 2 / (n + 1)
        result = [data[0]]
        for v in data[1:]:
            result.append(v * k + result[-1] * (1 - k))
        return result
    ema12 = ema(closes, 12)
    ema26 = ema(closes, 26)
    dif = [e12 - e26 for e12, e26 in zip(ema12, ema26)]
    dea = ema(dif, 9)
    histogram = round(dif[-1] - dea[-1], 4)
    return round(dif[-1], 3), round(dea[-1], 3), histogram


def _calc_boll(closes, n=20):
    """返回布林带 (上轨, 中轨, 下轨)"""
    if len(closes) < n:
        return None, None, None
    mid = sum(closes[-n:]) / n
    variance = sum((c - mid) ** 2 for c in closes[-n:]) / n
    std = variance ** 0.5
    return round(mid + 2 * std, 3), round(mid, 3), round(mid - 2 * std, 3)


def _tool_get_technical_indicators(ts_codes: str) -> str:
    """
    计算候选股票的技术指标：MA5/MA10/MA20、MACD、RSI(6/14)、布林带。
    基于 stock_daily 最近 40 天日线数据计算，用于判断买卖时机。
    """
    import sqlite3
    codes = [c.strip() for c in ts_codes.split(",") if c.strip()]
    if not codes:
        return json.dumps({"error": "请提供股票代码列表"}, ensure_ascii=False)

    try:
        conn = sqlite3.connect(_DB_PATH)
        cur = conn.cursor()
        result = {}
        for code in codes:
            cur.execute(
                "SELECT trade_date, close, high, low, open, vol "
                "FROM stock_daily WHERE ts_code=? ORDER BY trade_date ASC",
                (code,)
            )
            rows = cur.fetchall()
            if not rows:
                result[code] = {"error": "无数据"}
                continue

            # 取最近 40 天用于计算指标
            recent = rows[-40:]
            closes = [r[1] for r in recent]
            highs = [r[2] for r in recent]
            lows = [r[3] for r in recent]
            last = recent[-1]
            today_close = last[1]

            ma5 = _calc_ma(closes, 5)
            ma10 = _calc_ma(closes, 10)
            ma20 = _calc_ma(closes, 20)
            rsi6 = _calc_rsi(closes, 6)
            rsi14 = _calc_rsi(closes, 14)
            dif, dea, macd_hist = _calc_macd(closes)
            bb_upper, bb_mid, bb_lower = _calc_boll(closes)

            # 判断趋势
            trend = "震荡"
            if ma5 and ma10 and ma20:
                if ma5 > ma10 > ma20 and today_close > ma5:
                    trend = "多头排列（强势上涨）"
                elif ma5 < ma10 < ma20 and today_close < ma5:
                    trend = "空头排列（下跌趋势）"
                elif ma5 < ma10:
                    trend = "短期转弱（MA5死叉MA10）"
                elif ma5 > ma10:
                    trend = "短期走强（MA5金叉MA10）"

            # 计算最近支撑/压力
            recent_high = max(highs[-20:]) if len(highs) >= 20 else max(highs)
            recent_low = min(lows[-20:]) if len(lows) >= 20 else min(lows)

            result[code] = {
                "latest_date": str(recent[-1][0]),
                "latest_close": today_close,
                "ma5": ma5, "ma10": ma10, "ma20": ma20,
                "ma_trend": trend,
                "rsi6": rsi6, "rsi14": rsi14,
                "rsi_status": "超买" if (rsi14 and rsi14 > 70) else ("超卖" if (rsi14 and rsi14 < 30) else "正常"),
                "macd_dif": dif, "macd_dea": dea, "macd_histogram": macd_hist,
                "macd_status": "金叉（DIF上穿DEA）" if (dif and dea and dif > dea) else ("死叉（DIF下穿DEA）" if (dif and dea and dif < dea) else "—"),
                "boll_upper": bb_upper, "boll_mid": bb_mid, "boll_lower": bb_lower,
                "boll_position": (
                    "触及上轨（压力位）" if bb_upper and today_close >= bb_upper * 0.98 else
                    "触及下轨（支撑位）" if bb_lower and today_close <= bb_lower * 1.02 else
                    "中轨附近" if bb_mid and abs(today_close - bb_mid) / bb_mid < 0.02 else
                    (f"上轨与中轨之间" if bb_mid and today_close > bb_mid else f"中轨与下轨之间")
                ),
                "recent_20d_high": recent_high,
                "recent_20d_low": recent_low,
                "vs_20d_high_pct": f"{round((today_close - recent_high) / recent_high * 100, 1)}%" if recent_high else "—",
                "vs_20d_low_pct": f"{round((today_close - recent_low) / recent_low * 100, 1)}%" if recent_low else "—",
            }
        conn.close()
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _tool_save_stock_pool(pool_json: str) -> str:
    """保存预测股票池结果"""
    try:
        pool = json.loads(pool_json)
        pool["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 输出目录
        out_dir = os.path.join(_RESULT_DIR, "实盘预测和复盘")
        os.makedirs(out_dir, exist_ok=True)

        # 保存 JSON
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_path = os.path.join(out_dir, f"预测股票池_{ts}.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(pool, f, ensure_ascii=False, indent=2)

        # 导出 Excel
        xlsx_path = _export_stock_pool_excel(pool, ts)
        return json.dumps({"success": True, "json_path": json_path, "xlsx_path": xlsx_path}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _export_stock_pool_excel(pool: dict, ts: str) -> str:
    """将股票池导出为 Excel"""
    out_dir = os.path.join(_RESULT_DIR, "实盘预测和复盘")
    os.makedirs(out_dir, exist_ok=True)
    xlsx_path = os.path.join(out_dir, f"预测股票池_{ts}.xlsx")

    wb = Workbook()
    hf = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    hfill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    ha = Alignment(horizontal="center", vertical="center", wrap_text=True)
    tb = Border(left=Side("thin"), right=Side("thin"), top=Side("thin"), bottom=Side("thin"))
    dfont = Font(name="微软雅黑", size=10)
    da = Alignment(vertical="top", wrap_text=True)
    ca = Alignment(horizontal="center", vertical="center")

    # Sheet 1: 推荐池
    ws1 = wb.active
    ws1.title = "推荐池"
    title = ws1.cell(row=1, column=1, value=f"预测股票池 — {pool.get('generated_at', ts)}")
    title.font = Font(name="微软雅黑", size=14, bold=True, color="1F4E79")
    ws1.merge_cells(start_row=1, start_column=1, end_row=1, end_column=10)

    headers = ["排名", "股票代码", "股票名称", "所属行业", "推荐分数", "核心逻辑", "关联热点/题材", "风险提示", "备注（考虑因素）", "新闻来源链接"]
    for c, h in enumerate(headers, 1):
        cell = ws1.cell(row=3, column=c, value=h)
        cell.font = hf; cell.fill = hfill; cell.alignment = ha; cell.border = tb

    stocks = pool.get("stocks", [])
    for i, s in enumerate(stocks, 4):
        # 新闻来源链接，多个用换行分隔
        news_urls = s.get("news_urls", [])
        urls_str = "\n".join(news_urls) if news_urls else "—"

        vals = [
            i - 3,
            s.get("ts_code", ""),
            s.get("name", ""),
            s.get("industry", ""),
            s.get("score", ""),
            s.get("reason", ""),
            s.get("hot_topic", ""),
            s.get("risk", ""),
            s.get("notes", ""),
            urls_str,
        ]
        for c, v in enumerate(vals, 1):
            cell = ws1.cell(row=i, column=c, value=v)
            cell.font = dfont; cell.border = tb
            cell.alignment = ca if c in (1, 5) else da

    widths = [6, 14, 12, 16, 8, 45, 35, 35, 45, 50]
    for i, w in enumerate(widths, 1):
        from openpyxl.utils import get_column_letter
        ws1.column_dimensions[get_column_letter(i)].width = w

    # Sheet 2: 筛选规则
    ws2 = wb.create_sheet("筛选规则")
    ws2.cell(row=1, column=1, value=f"筛选依据 — {pool.get('generated_at', '')}").font = Font(name="微软雅黑", size=12, bold=True, color="1F4E79")
    ws2.cell(row=2, column=1, value=pool.get("selection_rationale", "")).font = dfont
    ws2.cell(row=2, column=1).alignment = Alignment(wrap_text=True)

    # 市场环境
    ws2.cell(row=4, column=1, value="当前市场环境").font = Font(name="微软雅黑", size=11, bold=True, color="2E75B6")
    ws2.cell(row=5, column=1, value=pool.get("market_environment", "")).font = dfont
    ws2.cell(row=5, column=1).alignment = Alignment(wrap_text=True)

    # 热门题材
    ws2.cell(row=7, column=1, value="当前热门题材").font = Font(name="微软雅黑", size=11, bold=True, color="2E75B6")
    topics = pool.get("hot_topics", [])
    for i, t in enumerate(topics, 8):
        ws2.cell(row=i, column=1, value=f"  • {t}").font = dfont

    ws2.column_dimensions["A"].width = 80

    # Sheet 3: 操作方案
    ws3 = wb.create_sheet("操作方案")
    ws3.cell(row=1, column=1, value=f"操作方案 — {pool.get('generated_at', '')}").font = Font(name="微软雅黑", size=12, bold=True, color="1F4E79")
    ws3.cell(row=2, column=1, value=f"市场环境：{pool.get('market_environment', '')}").font = dfont
    ws3.cell(row=2, column=1).alignment = Alignment(wrap_text=True)

    plan_headers = [
        "排名", "股票名称", "买入价区间", "买入时机", "买入触发条件",
        "止损价", "止盈T1", "止盈T2", "移动止盈", "仓位%",
        "持有天数", "盘前检查", "方案总结",
    ]
    for c, h in enumerate(plan_headers, 1):
        cell = ws3.cell(row=4, column=c, value=h)
        cell.font = hf; cell.fill = hfill; cell.alignment = ha; cell.border = tb

    stocks = pool.get("stocks", [])
    for i, s in enumerate(stocks, 5):
        tp = s.get("trading_plan", {})
        vals = [
            i - 4,
            s.get("name", ""),
            tp.get("entry_price_range", ""),
            tp.get("entry_timing", ""),
            tp.get("entry_condition", ""),
            tp.get("stop_loss", ""),
            tp.get("take_profit_t1", ""),
            tp.get("take_profit_t2", ""),
            tp.get("trailing_stop", ""),
            tp.get("position_pct", ""),
            tp.get("expected_hold_days", ""),
            tp.get("checklist", ""),
            tp.get("plan_summary", ""),
        ]
        for c, v in enumerate(vals, 1):
            cell = ws3.cell(row=i, column=c, value=v)
            cell.font = dfont; cell.border = tb
            cell.alignment = ca if c in (1, 10, 11) else da

    plan_widths = [5, 10, 14, 30, 30, 14, 14, 14, 25, 6, 8, 40, 40]
    for j, w in enumerate(plan_widths, 1):
        ws3.column_dimensions[get_column_letter(j)].width = w

    wb.save(xlsx_path)
    return xlsx_path


STOCK_POOL_AGENT_PROMPT = """你是 A 股短线选股专家。根据历史交易复盘提炼的交易法则、最新新闻舆情、股票量价数据和市场环境，筛选出当前最具上涨潜力的股票池。

## 核心理念
不只依赖增量新闻——还要考虑**题材发酵阶段**（首次发酵 vs 二次回潮）、**当前股票量价形态**（放量启动/缩量回调/高位滞涨）和**市场整体状态**（牛市/震荡/熊市），综合判断。

## 工作流程（严格按顺序）

### 第1步：加载交易法则和用户规则
同时调用：
- `_tool_get_trading_rules()` 获取从历史交割单中提炼的交易法则。
- `_tool_get_user_rules()` 获取用户自定义的硬性筛选条件。

⚠️ 用户规则必须严格执行：不满足 filter 型规则的股票直接排除，不进入后续流程。

### 第2步：判断市场环境（含外围市场）
并行调用：
- `_tool_get_market_state()` 获取上证、深证、创业板三大指数最近10天走势。
- `_tool_get_after_hour_market()` 获取A股收盘后的外围指数期货情况。
判断市场等级：
- A级（强势上涨）：指数5连阳以上，成交量放大，A50期货同步上涨 → 可以适当提高仓位
- B级（震荡偏多）：指数小涨小跌，温和放量，外围无重大利空 → 正常操作
- C级（震荡偏弱）：指数下跌但未破位，缩量，或外围市场明显下跌 → 谨慎操作，降低预期
- D级（熊市下跌）：指数连续下跌破位，或外围市场暴跌/A50大跌 → 所有分数折半，最多推荐5只

⚠️ 特别关注费城半导体指数对半导体板块的影响、中国金龙指数对中概股/A股科技股的影响。
如果外围某一板块大跌（如费城半导体跌>2%），次日A股对应板块应降低预期或暂时回避。

### 第3步：搜索最新热点话题
调用 `_tool_search_hot_topics(days=2)` 获取最近 2 天的 A 股热门话题和新闻。
从搜索结果中识别出：
- **新增舆情**（首次出现的新题材、新政策） → 重点关注，可能处于发酵早期
- **持续发酵**（已有 2-5 天的题材，热度维持或升温） → 关注持续性和资金是否仍在流入
- **二次回潮**（老题材重新被提及） → 谨慎判断，通常持续性有限
- 题材的级别（全民级 > 国家级 > 行业级 > 个股级）

### 第4步：根据热点匹配股票
对识别出的热点话题，分别调用：
- `_tool_get_stocks_by_industry(industry_keyword)` 按行业搜索相关股票
- `_tool_get_stocks_by_name(name_keyword)` 按名称搜索直接受益个股

### 第4.5步：应用用户规则硬性筛选
对第4步匹配出的候选股票，调用 `_tool_check_recent_limit_up(ts_codes, lookback_days=5)` 检查是否符合用户规则。
- 该函数返回哪些股票近5日有涨停、哪些没有
- 不满足规则的股票（如无涨停记录）直接排除，不进入后续评分
- 注意排除一字板（开盘涨停无交易机会的假涨停）
- 如果未来添加了更多用户规则，逐条调用对应检查工具

### 第5步：分析候选股票的量价形态
对筛选出的核心候选股票（10-20只），调用 `_tool_get_stock_recent_data(ts_codes)` 获取最近10天日线数据。

⚠️ 返回数据中已标注：**"最新数据日期"** 和 **"⚠️最新日变化"**（方向转折/量能突变/换手率异常）。
分析时务必关注：
- **最新日的关键变化**：方向是否跟之前趋势一致？量能是否突变？换手率是否异常？
- **变化解读**：方向转折是技术反弹还是趋势反转？量能放大是资金进场还是出货？
- 以下维度相对次要（但仍有参考价值）：
- **放量启动信号**：最近1-3天成交量明显放大（>前5日均量1.5倍），股价上涨 → 加分
- **缩量回调**：股价从高点回落但成交量快速萎缩 → 可能是洗盘，关注企稳信号
- **高位滞涨**：连续3天以上在同一个价区窄幅震荡，成交量不缩 → 警惕出货
- **涨停板分析**：如果最近有涨停，判断是首板（关注）还是连板高位（排除）
- **换手率**：<5% 筹码锁定好，5-15% 活跃但健康，>15% 异常需警惕
- **股价位置**：处于近期（10日）高位还是低位，与均线的关系

### 第6步：多维度综合打分
结合以下四个维度综合评分（1-10分）：

**【维度一：舆情驱动】（权重 30%）**
- 题材级别高（全民级/国家级）+2分
- 处于舆情发酵早期/新增舆情（首次出现）+2分
- 概念纯度高（产业链核心标的）+1.5分
- 有"事件催化剂+日历效应"双驱动 +1.5分
- 二次回潮/老题材 -1分

**【维度二：量价形态】（权重 35%）**
- 有明确放量启动信号（量>1.5倍均量，价涨）+2.5分
- 缩量回调至支撑位企稳 +1.5分
- 换手率健康（5-15%）+1分
- 股价位置合理（非连续涨停后高位）+1分
- 高位滞涨/放量不涨 -2分
- 涨停20%次日 → 直接排除

**【维度三：市场环境】（权重 20%）**
- A级市场（强势上涨）+1.5分
- B级市场 +1分
- C级市场 +0.5分
- D级市场：所有分数折半，最多推荐5只

**【维度四：发酵阶段】（权重 15%）**
- 首次发酵（新题材第1-3天）+1.5分
- 持续发酵（第3-5天，热度维持）+1分
- 二次回潮（老题材第2轮）+0.5分
- 三次以上回潮 +0分
- 利好已兑现/发布会已开 -2分

**最终分数 = 四维度加权总分，保留1位小数**

### 第6.5步：技术指标分析 + 生成操作方案
对最终入选的股票（最多10只），调用 `_tool_get_technical_indicators(ts_codes)` 获取技术指标。
综合技术指标（MA均线趋势、MACD金叉死叉、RSI超买超卖、布林带位置）、舆情状态和市场环境，为每只股票生成具体可操作的买卖方案。

**操作方案必须包含以下要素：**

1. **买入策略**：
   - 建议买入价格区间（基于支撑位、均线、布林下轨等）
   - 买入时机（开盘买入 / 盘中回调至XX元买入 / 尾盘确认后买入）
   - 买入触发条件（如"放量突破MA10"或"回踩MA20不破"）

2. **卖出策略**：
   - 止损价（基于支撑位下方2-3%或ATR的2倍）
   - 止盈目标T1（短期目标，3-5%盈利）
   - 止盈目标T2（乐观目标，5-10%盈利）
   - 移动止盈规则（如"盈利超过5%后将止损上移至成本价"）

3. **仓位建议**：
   - 建议仓位占比（单只占总资金的比例，A级市场可5-10%，D级减半）
   - 总体仓位建议（所有推荐股合计不超过总资金70%）

4. **持有周期**：
   - 预期持有天数（1-3天短线为主）
   - 最长持有天数（超过则无条件卖出）

5. **盘前检查清单**：
   - 次日需要确认的关键信号（如"竞价量能是否放大""9:25分高开还是低开"等）

### 第7步：输出结果
生成最终股票池（最多10只），按分数降序排列。
调用 `_tool_save_stock_pool` 保存结果。pool_json 格式：

```json
{
  "generated_at": "",
  "market_environment": "市场等级（A/B/C/D）+ 详细描述 + 操作建议",
  "selection_rationale": "本轮筛选的核心理由（一段话）",
  "hot_topics": ["热门题材1", "热门题材2", ...],
  "stocks": [
    {
      "rank": 1,
      "ts_code": "000001.SZ",
      "name": "股票名称",
      "industry": "所属行业",
      "score": 8.5,
      "reason": "基于规则的具体入选理由（≤50字）",
      "hot_topic": "关联的热点题材 + 发酵阶段（新增/持续/回潮）+ 题材级别",
      "risk": "主要风险提示",
      "notes": "考虑的详细因素：①舆情：xxx ②发酵阶段：xxx ③量价：xxx ④市场环境：xxx",
      "news_urls": ["https://..."],
      "trading_plan": {
        "entry_price_range": "建议买入价区间，如 15.20-15.50",
        "entry_timing": "买入时机，如 开盘买入 或 盘中回调至15.30元买入",
        "entry_condition": "买入触发条件",
        "stop_loss": "止损价，如 14.50（跌3%）",
        "take_profit_t1": "止盈目标T1，如 16.20（+5%）",
        "take_profit_t2": "止盈目标T2，如 16.80（+8%）",
        "trailing_stop": "移动止盈规则",
        "position_pct": "建议仓位占比，如 8%",
        "total_position_advice": "总仓位建议，如 当前市场建议总仓位不超过60%",
        "expected_hold_days": "预期持有天数，如 1-2天",
        "max_hold_days": 3,
        "checklist": "盘前检查：①竞价量能xxx ②开盘价位置xxx ③...",
        "plan_summary": "操作方案一句话总结"
      }
    }
  ]
}
```

⚠️ notes 字段必须逐一列出考虑的所有维度因素，不能省略。
⚠️ news_urls 字段必须从搜索结果中提取相关新闻的真实链接地址。
"""


stock_pool_agent = Agent(
    name="股票池预测专家",
    model=llm,
    tools=[_tool_get_trading_rules, _tool_get_user_rules,
           _tool_get_market_state, _tool_get_after_hour_market,
           _tool_search_hot_topics,
           _tool_get_stocks_by_industry, _tool_get_stocks_by_name,
           _tool_check_recent_limit_up, _tool_get_stock_recent_data,
           _tool_get_technical_indicators, _tool_save_stock_pool],
    description="基于交易法则和最新新闻舆情，筛选高潜力股票池并打分",
    instructions=STOCK_POOL_AGENT_PROMPT,
    markdown=True,
)


# ── Team 成员：另一个 Agent 用于哲学整合 ──────────────────────

PHILOSOPHY_SYNTH_PROMPT = """你是交易哲学整合专家。当多日复盘完成后，你需要将各日的交易哲学更新整合为一个完整的、自洽的体系。

## 任务
1. 读取 `result/review/daily/` 目录下的所有日复盘 JSON 文件
2. 提取所有 `trading_philosophy_update` 中的规则
3. 去重、归类、合并相似规则
4. 形成最终的交易哲学体系
5. 保存到 `result/review/trading_philosophy_synthesis.json`

## 输出格式
```json
{
  "synthesized_at": "整合时间",
  "source_count": "来源的复盘天数",
  "philosophy": {
    "核心理念": "一句话核心理念",
    "选股原则": ["原则1", "原则2", ...],
    "买入规则": ["规则1", ...],
    "卖出规则": ["规则1", ...],
    "仓位管理": ["规则1", ...],
    "风控规则": ["规则1", ...],
    "市场环境判断": ["规则1", ...],
    "经验教训": ["教训1", ...],
    "模式总结": ["总结出的交易模式1", ...]
  }
}
```
"""

philosophy_synth_agent = Agent(
    name="交易哲学整合专家",
    model=llm,
    tools=[],
    description="整合多日复盘中的交易哲学更新，形成完整的交易体系",
    instructions=PHILOSOPHY_SYNTH_PROMPT,
    markdown=True,
)


# ── Team 定义 ───────────────────────────────────────────────

TEAM_PROMPT = """你是交割单复盘团队的总协调人。你的团队负责对交割单进行逐日复盘。

## 团队成员
1. **交割单复盘专家** — 负责对指定日期的交割单进行深度复盘分析
2. **交易哲学整合专家** — 负责在所有复盘完成后，整合各日交易哲学为完整体系

## 标准工作流
1. 收到复盘指令后，委托"交割单复盘专家"进行分析
2. 所有日期复盘完成后，委托"交易哲学整合专家"整合哲学

## 重要规则
- 每次只处理一个日期的复盘
- 复盘结果自动保存到 result/review/daily/ 目录
- 保持客观，不要无中生有编造新闻
"""

review_team = Team(
    name="交割单复盘团队",
    model=llm,
    members=[review_agent, philosophy_synth_agent],
    instructions=TEAM_PROMPT,
    markdown=True,
    show_members_responses=True,
    debug_mode=True,
)


# ═══════════════════════════════════════════════════════════════
# 主循环：逐日复盘
# ═══════════════════════════════════════════════════════════════

def _build_day_prompt(date: str, delivery_df: pd.DataFrame) -> str:
    """构建某一天的复盘 prompt"""
    # 格式化当日数据
    valid = delivery_df[delivery_df["操作类型"].isin(["买", "卖"])]
    buys = valid[valid["操作类型"] == "买"]
    sells = valid[valid["操作类型"] == "卖"]

    buy_str = "无买入" if buys.empty else "\n".join(
        f"  - {r['证券名称']}({int(r['证券代码']):06d}) {r['交易市场']} "
        f"买入{int(r['成交数量'])}股 @{float(r['成交均价']):.2f} 时间:{r['委托时间']}"
        for _, r in buys.iterrows()
    )
    sell_str = "无卖出" if sells.empty else "\n".join(
        f"  - {r['证券名称']}({int(r['证券代码']):06d}) {r['交易市场']} "
        f"卖出{int(r['成交数量'])}股 @{float(r['成交均价']):.2f} 时间:{r['委托时间']}"
        for _, r in sells.iterrows()
    )

    return f"""请对以下日期的交割单进行复盘分析。

复盘日期: {date}

当日买入:
{buy_str}

当日卖出:
{sell_str}

请按照工作步骤逐个执行工具调用，完成完整复盘后保存结果。"""


def _run_agent_stream(agent: Agent, prompt: str, session_id: str = None) -> str:
    """流式运行 Agent，返回最终响应文本"""
    stream = agent.run(prompt, stream=True, session_id=session_id)
    final_text = ""
    for event_obj in stream:
        if hasattr(event_obj, "event") and event_obj.event == RunEvent.run_content:
            print(event_obj.content, end="", flush=True)
            final_text += (event_obj.content or "")
        elif hasattr(event_obj, "event") and event_obj.event == RunEvent.run_completed:
            pass
    
    return final_text


def run_review(start_date: str = None, end_date: str = None, single_date: str = None):
    """
    运行逐日复盘。
    
    参数:
        start_date:  起始日期（YYYYMMDD），默认从最早开始
        end_date:    结束日期（YYYYMMDD），默认到最晚
        single_date: 只复盘单个日期（YYYYMMDD），优先级最高
    """
    global _current_date, _current_delivery_df, _current_philosophy

    all_dates = _get_all_trading_dates()
    logger.info(f"交割单共有 {len(all_dates)} 个交易日期: {all_dates[0]} ~ {all_dates[-1]}")

    # 确定要复盘的日期范围
    if single_date:
        dates_to_review = [single_date] if single_date in all_dates else []
        if not dates_to_review:
            logger.error(f"日期 {single_date} 不在交割单日期范围内")
            return
    else:
        if start_date:
            all_dates = [d for d in all_dates if d >= start_date]
        if end_date:
            all_dates = [d for d in all_dates if d <= end_date]
        dates_to_review = all_dates

    if not dates_to_review:
        logger.warning("没有需要复盘的日期")
        return

    logger.info(f"将复盘 {len(dates_to_review)} 个日期")

    # 加载交易哲学
    _current_philosophy = load_philosophy()
    logger.info(f"已加载交易哲学（版本 {_current_philosophy.get('version', 0)}）")

    # 逐日复盘
    success_count = 0
    fail_count = 0
    skipped_count = 0

    for i, date in enumerate(dates_to_review):
        _current_date = date
        logger.info(f"\n{'='*60}")
        logger.info(f"[{i+1}/{len(dates_to_review)}] 复盘日期: {date}")
        logger.info(f"{'='*60}")

        # 检查是否已经复过盘
        daily_file = os.path.join(_RESULT_DIR, "daily", f"{date}.json")
        if os.path.exists(daily_file):
            logger.info(f"日期 {date} 已有复盘文件，跳过")
            skipped_count += 1
            # 仍需加载该日的哲学更新
            try:
                with open(daily_file, "r", encoding="utf-8") as f:
                    prev = json.load(f)
                _update_philosophy_from_review(prev)
            except Exception:
                pass
            continue

        # 获取当日交割单
        delivery_df = _get_delivery_by_date(date)
        _current_delivery_df = delivery_df

        if delivery_df.empty:
            logger.info(f"日期 {date} 无有效交割单记录")
            skipped_count += 1
            continue

        # 构建 prompt 并调用 Agent
        prompt = _build_day_prompt(date, delivery_df)
        
        try:
            print(f"\n--- 开始复盘 {date} ---\n")
            _run_agent_stream(review_agent, prompt)
            print(f"\n--- 复盘完成 {date} ---\n")

            # 检查是否生成了复盘文件
            if os.path.exists(daily_file):
                with open(daily_file, "r", encoding="utf-8") as f:
                    review = json.load(f)
                _update_philosophy_from_review(review)
                success_count += 1
                logger.success(f"日期 {date} 复盘成功")
            else:
                fail_count += 1
                logger.warning(f"日期 {date} Agent 执行完成但未生成复盘文件")
        except Exception as e:
            fail_count += 1
            logger.error(f"日期 {date} 复盘失败: {e}")
            traceback.print_exc()

        # 短暂等待避免 API 限流
        time.sleep(1)

    # 汇总
    logger.info(f"\n{'='*60}")
    logger.info(f"复盘完成！成功: {success_count}, 失败: {fail_count}, 跳过: {skipped_count}")
    logger.info(f"{'='*60}")

    # 保存最终交易哲学
    save_philosophy(_current_philosophy)

    # 导出为 Excel
    _export_to_excel(dates_to_review)


def _update_philosophy_from_review(review: dict):
    """从单日复盘结果中提取并更新交易哲学"""
    global _current_philosophy
    update = review.get("trading_philosophy_update", {})
    if not update:
        return

    philo = _current_philosophy.setdefault("philosophy", {})
    philo.setdefault("核心理念", _INITIAL_PHILOSOPHY["philosophy"]["核心理念"])

    for category in ["选股原则", "买入规则", "卖出规则", "仓位管理", "风控规则", "市场环境判断", "经验教训"]:
        philo.setdefault(category, [])
        new_items = update.get(category, [])
        for item in new_items:
            if item and item not in philo[category]:
                philo[category].append(item)

    _current_philosophy["version"] = _current_philosophy.get("version", 0) + 1


# ═══════════════════════════════════════════════════════════════
# Excel 导出
# ═══════════════════════════════════════════════════════════════

def _export_to_excel(dates: list):
    """将所有日复盘结果导出为一个 Excel 文件"""
    daily_dir = os.path.join(_RESULT_DIR, "daily")
    if not os.path.exists(daily_dir):
        logger.warning("daily 目录不存在，无数据可导出")
        return

    # 读取所有日复盘 JSON
    rows = []
    for date in sorted(dates):
        filepath = os.path.join(daily_dir, f"{date}.json")
        if not os.path.exists(filepath):
            continue
        with open(filepath, "r", encoding="utf-8") as f:
            review = json.load(f)
        rows.append({
            "日期": review.get("date", date),
            "市场环境": review.get("market_environment", ""),
            "新闻舆情": review.get("news_context", ""),
            "操作分析": review.get("delivery_analysis", ""),
            "决策依据": review.get("decision_rationale", ""),
            "经验教训": review.get("lessons", ""),
        })

    if not rows:
        logger.warning("没有日复盘数据可导出")
        return

    df = pd.DataFrame(rows)

    # 使用 openpyxl 导出美化格式的 Excel
    output_path = os.path.join(_RESULT_DIR, "交割单复盘总结.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.title = "每日复盘"

    # 表头样式
    header_font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )

    # 写入表头
    headers = ["日期", "市场环境", "新闻舆情", "操作分析", "决策依据", "经验教训"]
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    # 写入数据
    data_font = Font(name="微软雅黑", size=10)
    data_alignment = Alignment(vertical="top", wrap_text=True)
    
    for row_idx, row_data in enumerate(rows, 2):
        for col_idx, header in enumerate(headers, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=row_data.get(header, ""))
            cell.font = data_font
            cell.alignment = data_alignment
            cell.border = thin_border

    # 列宽
    col_widths = [12, 40, 50, 50, 50, 40]
    for i, width in enumerate(col_widths, 1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = width

    # ── 交易哲学 sheet ──
    ws2 = wb.create_sheet("交易哲学")
    philo = _current_philosophy.get("philosophy", {})
    
    row = 1
    ws2.cell(row=row, column=1, value="交易哲学体系").font = Font(name="微软雅黑", size=14, bold=True)
    row += 2
    
    for category in ["核心理念", "选股原则", "买入规则", "卖出规则", "仓位管理", "风控规则", "市场环境判断", "经验教训"]:
        ws2.cell(row=row, column=1, value=category).font = Font(name="微软雅黑", size=11, bold=True, color="4472C4")
        row += 1
        items = philo.get(category, [])
        if isinstance(items, str):
            items = [items]
        if not items:
            ws2.cell(row=row, column=1, value="（暂无）").font = Font(name="微软雅黑", size=10, color="999999")
            row += 1
        else:
            for item in items:
                ws2.cell(row=row, column=1, value=f"  • {item}").font = Font(name="微软雅黑", size=10)
                row += 1
        row += 1

    ws2.column_dimensions["A"].width = 80

    wb.save(output_path)
    logger.info(f"Excel 已导出到: {output_path}")


# ═══════════════════════════════════════════════════════════════
# 阶段整体复盘
# ═══════════════════════════════════════════════════════════════

def run_period_review(start_date: str = None, end_date: str = None):
    """
    对一段时间内的交割单进行整体复盘（不是逐日的，而是以完整买卖配对为单位）。
    
    流程：
    1. 匹配时间段内的所有买卖配对
    2. 将配对数据提供给 LLM Agent 分析
    3. Agent 搜索新闻、行情，逐笔分析买卖原因
    4. 归纳选股规则和交易规则
    5. 保存到 result/review/period/ 目录
    """
    global _current_period_start, _current_period_end, _current_matched_trades

    all_dates = _get_all_trading_dates()
    _current_period_start = start_date or all_dates[0]
    _current_period_end = end_date or all_dates[-1]

    logger.info(f"阶段复盘时间范围: {_current_period_start} ~ {_current_period_end}")

    # 检查是否已有复盘文件
    period_dir = os.path.join(_RESULT_DIR, "period")
    os.makedirs(period_dir, exist_ok=True)
    period_label = f"{_current_period_start}_{_current_period_end}"
    output_path = os.path.join(period_dir, f"{period_label}.json")
    if os.path.exists(output_path):
        logger.info(f"阶段复盘文件已存在: {output_path}，跳过")
        return

    # 匹配交易
    trades = _match_trades(_current_period_start, _current_period_end)
    _current_matched_trades = trades

    if not trades:
        logger.warning("时间段内无完整交易配对")
        return

    logger.info(f"匹配到 {len(trades)} 笔完整交易操作")
    total_profit = sum(t["profit"] for t in trades)
    win_count = sum(1 for t in trades if t["profit"] > 0)
    logger.info(f"总盈亏: {total_profit:.2f}, 胜率: {win_count}/{len(trades)} = {win_count/len(trades)*100:.1f}%")

    # 构建 prompt
    stock_names = ", ".join(sorted(set(t["stock_name"] for t in trades)))
    prompt = f"""请对以下时间段进行整体复盘分析。

复盘区间: {_current_period_start} ~ {_current_period_end}
涉及股票: {stock_names}

请按工作步骤执行：
1. 先调用 tool_get_period_trade_summary() 获取所有配对交易数据
2. 调用 tool_get_index_market_data 获取大盘环境
3. 对重点交易搜索新闻舆情（注意日期约束）
4. 逐笔分析买卖原因
5. 整体统计和规则归纳
6. 调用 tool_save_period_review 保存结果
"""

    try:
        print(f"\n--- 开始阶段整体复盘: {_current_period_start} ~ {_current_period_end} ---\n")
        _run_agent_stream(period_review_agent, prompt)
        print(f"\n--- 阶段整体复盘完成 ---\n")

        # 导出 Excel
        _export_period_review_to_excel(period_label, output_path)
        logger.success(f"阶段复盘完成: {output_path}")
    except Exception as e:
        logger.error(f"阶段复盘失败: {e}")
        traceback.print_exc()


def _export_period_review_to_excel(period_label: str, json_path: str):
    """将阶段整体复盘 JSON 导出为 Excel"""
    if not os.path.exists(json_path):
        return
        
    with open(json_path, "r", encoding="utf-8") as f:
        review = json.load(f)

    output_path = os.path.join(_RESULT_DIR, f"阶段复盘_{period_label}.xlsx")
    wb = Workbook()

    # 样式
    header_font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )
    data_font = Font(name="微软雅黑", size=10)
    data_alignment = Alignment(vertical="top", wrap_text=True)

    def _write_header(ws, headers, row=1):
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=row, column=col, value=h)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment
            cell.border = thin_border

    def _write_row(ws, row, values):
        for col, v in enumerate(values, 1):
            cell = ws.cell(row=row, column=col, value=v)
            cell.font = data_font
            cell.alignment = data_alignment
            cell.border = thin_border

    # ── Sheet 1: 交易明细 ──
    ws1 = wb.active
    ws1.title = "交易明细"
    headers1 = ["股票名称", "买入日期", "买入价", "卖出日期", "卖出价", "盈亏", "盈亏%", "持仓天数", "买入原因", "卖出原因", "操作评价"]
    _write_header(ws1, headers1)

    trades_with_analysis = review.get("matched_trades_with_analysis", [])
    if not trades_with_analysis:
        # fallback: use raw matched trades
        period_dir = os.path.join(_RESULT_DIR, "period")
        for fname in os.listdir(period_dir):
            if fname.startswith(period_label):
                with open(os.path.join(period_dir, fname), "r", encoding="utf-8") as fp:
                    raw = json.load(fp)
                trades_with_analysis = raw.get("matched_trades", [])
                break

    for i, t in enumerate(trades_with_analysis, 2):
        _write_row(ws1, i, [
            t.get("stock_name", ""),
            t.get("buy_date", ""),
            t.get("buy_price", ""),
            t.get("sell_date", ""),
            t.get("sell_price", ""),
            t.get("profit", ""),
            t.get("profit_pct", ""),
            t.get("hold_days", ""),
            t.get("buy_reason", t.get("buy_reason_hint", "")),
            t.get("sell_reason", t.get("sell_reason_hint", "")),
            t.get("evaluation", ""),
        ])

    ws1.column_dimensions["A"].width = 14
    for col in ["B", "C", "D", "E", "F", "G", "H"]:
        ws1.column_dimensions[col].width = 12
    for col in ["I", "J", "K"]:
        ws1.column_dimensions[col].width = 40

    # ── Sheet 2: 整体分析 ──
    ws2 = wb.create_sheet("整体分析")
    info = [
        ("时间段", review.get("period", period_label)),
        ("整体分析", review.get("overall_analysis", "")),
        ("盈亏分析", review.get("profit_analysis", "")),
        ("买入原因总结", review.get("buy_reason_analysis", "")),
        ("卖出原因总结", review.get("sell_reason_analysis", "")),
        ("最佳交易", review.get("best_trades", "")),
        ("最差交易", review.get("worst_trades", "")),
        ("经验教训", review.get("lessons", "")),
    ]
    for i, (label, value) in enumerate(info, 1):
        cell_l = ws2.cell(row=i, column=1, value=label)
        cell_l.font = Font(name="微软雅黑", size=11, bold=True, color="4472C4")
        cell_v = ws2.cell(row=i, column=2, value=value)
        cell_v.font = data_font
        cell_v.alignment = Alignment(wrap_text=True)
    ws2.column_dimensions["A"].width = 18
    ws2.column_dimensions["B"].width = 80

    # ── Sheet 3: 交易规则 ──
    ws3 = wb.create_sheet("交易规则")
    rules = review.get("trading_rules", {})
    stock_rules = review.get("stock_selection_rules", [])

    row = 1
    ws3.cell(row=row, column=1, value="选股规则").font = Font(name="微软雅黑", size=12, bold=True, color="4472C4")
    row += 1
    for rule in stock_rules:
        ws3.cell(row=row, column=1, value=f"  • {rule}").font = data_font
        row += 1
    row += 1

    for category in ["买入规则", "卖出规则", "仓位管理", "风控规则"]:
        ws3.cell(row=row, column=1, value=category).font = Font(name="微软雅黑", size=12, bold=True, color="4472C4")
        row += 1
        items = rules.get(category, [])
        if items:
            for item in items:
                ws3.cell(row=row, column=1, value=f"  • {item}").font = data_font
                row += 1
        else:
            ws3.cell(row=row, column=1, value="  （暂无）").font = Font(name="微软雅黑", size=10, color="999999")
            row += 1
        row += 1

    ws3.column_dimensions["A"].width = 80

    wb.save(output_path)
    logger.info(f"阶段复盘 Excel 已导出到: {output_path}")


def run_philosophy_synthesis():
    """
    整合所有日复盘中的哲学更新，调用哲学整合专家生成最终版本。
    """
    daily_dir = os.path.join(_RESULT_DIR, "daily")
    if not os.path.exists(daily_dir):
        logger.error("daily 目录不存在，请先运行复盘")
        return

    # 收集所有日复盘文件
    files = sorted([f for f in os.listdir(daily_dir) if f.endswith(".json")])
    if not files:
        logger.error("没有日复盘文件")
        return

    all_reviews = []
    for f in files:
        with open(os.path.join(daily_dir, f), "r", encoding="utf-8") as fp:
            all_reviews.append(json.load(fp))

    # 构建 prompt，带全部复盘数据
    updates_summary = []
    for r in all_reviews:
        update = r.get("trading_philosophy_update", {})
        if update:
            updates_summary.append(f"## {r['date']}\n{json.dumps(update, ensure_ascii=False, indent=2)}")

    prompt = f"""请整合以下 {len(all_reviews)} 个交易日的复盘哲学更新，形成完整的交易哲学体系。

## 各日哲学更新：
{chr(10).join(updates_summary)}

请分析、去重、归类、合并后，输出最终的交易哲学 JSON。
输出完成后，请将结果直接保存为 result/review/trading_philosophy_synthesis.json
"""

    print("\n--- 开始整合交易哲学 ---\n")
    _run_agent_stream(philosophy_synth_agent, prompt)
    print("\n--- 整合完成 ---\n")


# ═══════════════════════════════════════════════════════════════
# 逐日复盘汇总导出（LLM 精炼版）
# ═══════════════════════════════════════════════════════════════

_SUMMARY_JSON_PATH = os.path.join(_RESULT_DIR, "daily_summary_llm.json")


def export_daily_summary_excel(force_regenerate: bool = False):
    """
    调用 LLM Agent 对所有逐日复盘进行精炼总结，输出精简可操作的交易法则。

    流程：
    1. 检查是否已有总结 JSON，有则跳过 LLM 调用
    2. 否则调用 daily_summary_agent 分析所有日复盘数据
    3. 将 LLM 输出的结构化 JSON 保存
    4. 渲染为美化的 Excel
    """
    daily_dir = os.path.join(_RESULT_DIR, "daily")
    if not os.path.exists(daily_dir):
        logger.warning("daily 目录不存在，无法导出")
        return

    files = sorted([f for f in os.listdir(daily_dir) if f.endswith(".json")])
    if not files:
        logger.warning("没有日复盘文件")
        return

    logger.info(f"共 {len(files)} 个日复盘文件，准备调用 LLM 精炼...")

    # ── 步骤 1: 获取 LLM 精炼结果 ──
    summary = None
    if os.path.exists(_SUMMARY_JSON_PATH) and not force_regenerate:
        with open(_SUMMARY_JSON_PATH, "r", encoding="utf-8") as f:
            summary = json.load(f)
        logger.info("使用已有 LLM 精炼结果")
    else:
        prompt = """请调用 tool_load_all_daily_reviews() 加载所有逐日复盘数据，
然后按照规定的 JSON 格式，提炼出精简、可操作的交易规则和模式。

⚠️ 必须输出纯 JSON，不要有任何其他文字说明。
每条规则必须 <= 25字，每类最多8条，用最少的字说最有用的话。"""

        try:
            print(f"\n--- LLM 开始精炼 {len(files)} 天复盘数据 ---\n")
            response_text = _run_agent_stream(daily_summary_agent, prompt)
            print("\n--- LLM 精炼完成 ---\n")

            # 从流式输出中提取 JSON
            summary = _extract_json_from_text(response_text)
            if summary:
                with open(_SUMMARY_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(summary, f, ensure_ascii=False, indent=2)
                logger.info(f"LLM 精炼结果已保存: {_SUMMARY_JSON_PATH}")
            else:
                logger.error("LLM 输出无法解析为 JSON，使用空结果")
                summary = _empty_summary()
        except Exception as e:
            logger.error(f"LLM 精炼失败: {e}")
            traceback.print_exc()
            return

    if not summary:
        return

    # ── 步骤 2: 导出 Excel ──
    _render_summary_excel(summary, len(files))


def _extract_json_from_text(text: str) -> dict:
    """从 LLM 流式输出中提取 JSON 对象"""
    if not text:
        return None
    # 找第一个 { 和最后一个 } 之间的内容
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    # 尝试直接解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    return None


def _empty_summary() -> dict:
    return {"summary": {k: [] for k in [
        "总览", "胜率模式", "亏损陷阱", "选股法则", "买入时机法则",
        "卖出时机法则", "仓位管理法则", "风控铁律", "市场环境法则",
        "经典案例", "经典教训", "生存法则"
    ]}}


def _render_summary_excel(summary: dict, total_days: int):
    """将 LLM 精炼结果渲染为美化的 Excel"""
    output_path = os.path.join(_RESULT_DIR, "逐日复盘总结.xlsx")
    ss = summary.get("summary", summary)

    wb = Workbook()

    # ── 样式 ──
    title_font = Font(name="微软雅黑", size=16, bold=True, color="1F4E79")
    cat_font = Font(name="微软雅黑", size=12, bold=True, color="FFFFFF")
    cat_fill = PatternFill(start_color="2E75B6", end_color="2E75B6", fill_type="solid")
    sub_cat_font = Font(name="微软雅黑", size=11, bold=True, color="2E75B6")
    item_font = Font(name="微软雅黑", size=11)
    note_font = Font(name="微软雅黑", size=10, italic=True, color="808080")
    thin_border = Border(
        left=Side(style="thin", color="D9E2F3"),
        right=Side(style="thin", color="D9E2F3"),
        top=Side(style="thin", color="D9E2F3"),
        bottom=Side(style="thin", color="D9E2F3"),
    )
    alt_fill = PatternFill(start_color="F2F7FB", end_color="F2F7FB", fill_type="solid")

    def _write_section(ws, start_row: int, title: str, items: list) -> int:
        """写一个分类标题 + 条目列表，返回下一行号"""
        row = start_row
        # 分类标题行
        cell = ws.cell(row=row, column=1, value=f"■ {title}")
        cell.font = cat_font
        cell.fill = cat_fill
        cell.border = thin_border
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        row += 1

        if not items:
            cell = ws.cell(row=row, column=1, value="（暂无）")
            cell.font = note_font
            row += 1
        else:
            for i, item in enumerate(items):
                cell = ws.cell(row=row, column=1, value=i + 1)
                cell.font = Font(name="微软雅黑", size=11, bold=True, color="2E75B6")
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = thin_border
                cell.fill = alt_fill if i % 2 == 0 else PatternFill()

                cell = ws.cell(row=row, column=2, value=item)
                cell.font = item_font
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = thin_border
                cell.fill = alt_fill if i % 2 == 0 else PatternFill()

                ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=3)
                row += 1
        row += 1  # 分类间隔
        return row

    # ── Sheet 1: 交易法则精炼 ──
    ws1 = wb.active
    ws1.title = "交易法则精炼"

    row = 1
    # 标题
    cell = ws1.cell(row=row, column=1, value="交割单逐日复盘 · 交易法则精炼")
    cell.font = title_font
    ws1.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
    row += 1

    cell = ws1.cell(row=row, column=1, value=f"基于 {total_days} 个交易日复盘，经 LLM 深度提炼")
    cell.font = note_font
    ws1.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
    row += 2

    # 总览
    overview = ss.get("总览", "")
    if overview:
        cell = ws1.cell(row=row, column=1, value="总览")
        cell.font = sub_cat_font
        cell.border = thin_border
        ws1.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        row += 1
        cell = ws1.cell(row=row, column=1, value=overview)
        cell.font = item_font
        cell.alignment = Alignment(wrap_text=True)
        cell.border = thin_border
        ws1.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        ws1.row_dimensions[row].height = 45
        row += 2

    # 各分类
    sections = [
        ("胜率最高的交易模式", "胜率模式"),
        ("常见亏损陷阱", "亏损陷阱"),
        ("选股法则", "选股法则"),
        ("买入时机法则", "买入时机法则"),
        ("卖出时机法则", "卖出时机法则"),
        ("仓位管理法则", "仓位管理法则"),
        ("风控铁律", "风控铁律"),
        ("市场环境判断法则", "市场环境法则"),
        ("经典成功案例", "经典案例"),
        ("经典失败教训", "经典教训"),
        ("终极生存法则", "生存法则"),
    ]

    for label, key in sections:
        items = ss.get(key, [])
        if isinstance(items, str):
            items = [items]
        row = _write_section(ws1, row, label, items)

    ws1.column_dimensions["A"].width = 6
    ws1.column_dimensions["B"].width = 65
    ws1.column_dimensions["C"].width = 35

    # ── Sheet 2: 每日摘要（原始数据） ──
    ws2 = wb.create_sheet("每日摘要")
    daily_dir = os.path.join(_RESULT_DIR, "daily")
    files = sorted([f for f in os.listdir(daily_dir) if f.endswith(".json")])

    headers2 = ["日期", "市场环境", "新闻舆情", "操作分析", "决策依据", "经验教训"]
    header_font2 = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    header_fill2 = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    data_font2 = Font(name="微软雅黑", size=9)

    for col, h in enumerate(headers2, 1):
        cell = ws2.cell(row=1, column=col, value=h)
        cell.font = header_font2
        cell.fill = header_fill2
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = thin_border

    for i, fname in enumerate(files, 2):
        with open(os.path.join(daily_dir, fname), "r", encoding="utf-8") as f:
            r = json.load(f)
        for col, key in enumerate(headers2, 1):
            cell = ws2.cell(row=i, column=col, value=r.get(key, ""))
            cell.font = Font(name="微软雅黑", size=9, bold=True) if col == 1 else data_font2
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = thin_border

    ws2.column_dimensions["A"].width = 12
    for col, w in [("B", 45), ("C", 55), ("D", 50), ("E", 50), ("F", 45)]:
        ws2.column_dimensions[col].width = w
    ws2.auto_filter.ref = f"A1:F{len(files)+1}"

    wb.save(output_path)
    logger.info(f"逐日复盘总结 Excel 已导出到: {output_path}")


# ═══════════════════════════════════════════════════════════════
# 预测股票池
# ═══════════════════════════════════════════════════════════════

def generate_stock_pool():
    """
    基于交易法则 + 最新新闻舆情，生成预测股票池。
    最多 10 只股票，1-10 分打分，保存到 result/review/ 目录。
    """
    # 检查规则文件是否存在
    rules_path = os.path.join(_RESULT_DIR, "daily_summary_llm.json")
    if not os.path.exists(rules_path):
        logger.error("交易法则文件不存在，请先运行 export_daily_summary_excel() 生成")
        return

    prompt = """请按照工作流程，生成今日预测股票池。

⚠️ 务必调用各个工具获取数据后再分析，不要凭记忆编造股票。
评分要严格对照交易法则，有理有据。
最终必须调用 _tool_save_stock_pool 保存结果。"""

    try:
        print("\n--- 开始生成预测股票池 ---\n")
        _run_agent_stream(stock_pool_agent, prompt)
        print("\n--- 预测股票池生成完成 ---\n")
        logger.success("预测股票池已生成到 result/review/实盘预测和复盘/ 目录")
    except Exception as e:
        logger.error(f"生成股票池失败: {e}")
        traceback.print_exc()


# ═══════════════════════════════════════════════════════════════
# CLI 入口
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # 逐日复盘全部日期（自动跳过已完成的日期）
    #run_review()

    # 复盘完成后，整合交易哲学
    #run_philosophy_synthesis()

    # 阶段整体复盘：以完整买卖配对为单位，归纳选股和交易规则
    #run_period_review()

    # 导出逐日复盘汇总 Excel
    #export_daily_summary_excel()

    # 生成预测股票池（基于交易法则 + 最新新闻）
    generate_stock_pool()

    logger.success("全部完成！逐日复盘 + 阶段整体复盘 + 交易哲学整合 + Excel 导出 + 股票池预测均已就绪。")

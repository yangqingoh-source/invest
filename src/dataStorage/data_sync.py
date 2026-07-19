"""
指数数据同步
===========
从 Tushare 下载指数基本信息和指数日线行情，存入 SQLite。

流程:
    1. 同步指数基本信息（全量 upsert）
    2. 从 index_basic 表读取所有指数代码
    3. 逐个指数增量同步日线行情

用法:
    python data_sync.py
"""

import os
import time
import yaml

from config.common import CONFIG_PATH
from tushare_client import TushareClient
from sqlite_helper import SqliteHelper
from table_definitions import TABLE_DEFINITIONS, generate_ddl


# ============================================================
# 配置加载
# ============================================================

def _load_config(config_path: str = CONFIG_PATH) -> dict:
    """加载配置文件，并将相对路径转为绝对路径"""
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    base_dir = cfg.get("base_dir", "")
    db_path = cfg["database"]["sqlite_path"]
    if base_dir and not os.path.isabs(db_path):
        cfg["database"]["sqlite_path"] = os.path.join(base_dir, db_path)
    return cfg


# ============================================================
# 建表
# ============================================================

def _ensure_table(db: SqliteHelper, table_name: str):
    """若表不存在，用带注释的 DDL 建表"""
    if db.table_exists(table_name):
        return

    table_def = TABLE_DEFINITIONS[table_name]
    ddl = generate_ddl(table_def)
    db.create_table_from_ddl(ddl)
    print(f"[建表] '{table_name}' 创建完成（含字段注释）")


# ============================================================
# 1. 同步指数基本信息（doc_id=94）
# ============================================================

def sync_index_basic(db: SqliteHelper, client: TushareClient):
    """
    下载全市场指数基本信息，upsert 到 index_basic 表
    """
    table_name = "index_basic"
    print(f"\n{'='*50}")
    print(f"[1/4] 同步指数基本信息 (index_basic)")
    print(f"{'='*50}")

    _ensure_table(db, table_name)

    df = client.get_index_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条指数基本信息")

    table_def = TABLE_DEFINITIONS[table_name]
    db.save_dataframe(df, table_name, if_exists="upsert",
                      primary_keys=table_def.primary_keys)
    print(f"[完成] index_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 2. 同步指数日线行情（doc_id=95）
# ============================================================

def sync_index_daily(db: SqliteHelper, client: TushareClient,
                     codes: list = None, interval: float = 0.3):
    """
    同步指数日线行情到 index_daily 表

    参数:
        db:       SqliteHelper 实例
        client:   TushareClient 实例
        codes:    指数代码列表，如 ['000001.SH', '399300.SZ']；
                  为 None 时从 index_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    table_name = "index_daily"
    print(f"\n{'='*50}")
    print(f"[2/4] 同步指数日线行情 (index_daily)")
    print(f"{'='*50}")

    _ensure_table(db, table_name)

    # 获取指数代码列表
    if codes:
        index_codes = codes
        print(f"[参数] 指定 {len(index_codes)} 个指数代码")
    else:
        try:
            codes_df = db.query("SELECT ts_code FROM index_basic")
        except Exception:
            print("[跳过] index_basic 表不存在或为空，请先同步指数基本信息")
            return

        if codes_df.empty:
            print("[跳过] index_basic 表中无指数代码")
            return

        index_codes = codes_df["ts_code"].dropna().tolist()
        print(f"[读取] 从 index_basic 获取 {len(index_codes)} 个指数代码")

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(index_codes):
        print(f"[{i + 1}/{len(index_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该指数的上次同步日期
            last = db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载日线数据（有 last_date 则增量，无则全量）
            if last_date:
                df = client.get_index_daily(ts_code, start_date=last_date)
            else:
                df = client.get_index_daily(ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            db.save_dataframe(df, table_name, if_exists="upsert",
                              primary_keys=table_def.primary_keys)

            # 更新增量日志：记录该指数最新 trade_date
            new_last = str(df["trade_date"].max())
            db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔，避免频率过高
        if i < len(index_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] index_daily 同步完成，共写入 {total_rows} 行")


# ============================================================
# 3. 同步ETF基础信息（doc_id=385）
# ============================================================

def sync_etf_basic(db: SqliteHelper, client: TushareClient):
    """
    下载全量ETF基础信息，upsert 到 etf_basic 表
    """
    table_name = "etf_basic"
    print(f"\n{'='*50}")
    print(f"[3/4] 同步ETF基础信息 (etf_basic)")
    print(f"{'='*50}")

    _ensure_table(db, table_name)

    df = client.get_etf_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条ETF基础信息")

    table_def = TABLE_DEFINITIONS[table_name]
    db.save_dataframe(df, table_name, if_exists="upsert",
                      primary_keys=table_def.primary_keys)
    print(f"[完成] etf_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 4. 同步ETF基准指数列表（doc_id=386）
# ============================================================

def sync_etf_index(db: SqliteHelper, client: TushareClient):
    """
    下载全量ETF基准指数列表，upsert 到 etf_index 表
    """
    table_name = "etf_index"
    print(f"\n{'='*50}")
    print(f"[4/4] 同步ETF基准指数列表 (etf_index)")
    print(f"{'='*50}")

    _ensure_table(db, table_name)

    df = client.get_etf_index()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条ETF基准指数")

    table_def = TABLE_DEFINITIONS[table_name]
    db.save_dataframe(df, table_name, if_exists="upsert",
                      primary_keys=table_def.primary_keys)
    print(f"[完成] etf_index 同步完成，共 {len(df)} 条")


# ============================================================
# 主入口
# ============================================================

def main():
    cfg = _load_config()
    db_path = cfg["database"]["sqlite_path"]

    with SqliteHelper(db_path) as db:
        client = TushareClient.from_yaml(CONFIG_PATH)

        # 1. 同步指数基本信息
        sync_index_basic(db, client)

        # 2. 读取指数代码，逐个增量同步日线
        sync_index_daily(db, client)

        # 3. 同步ETF基础信息
        sync_etf_basic(db, client)

        # 4. 同步ETF基准指数列表
        sync_etf_index(db, client)

    print(f"\n{'='*50}")
    print("全部同步完成")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()

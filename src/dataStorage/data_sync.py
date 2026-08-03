"""
指数数据同步
===========
从 Tushare 下载指数基本信息、日线行情、每日指标、ETF信息，存入 SQLite。

流程:
    1. 同步指数基本信息（全量 upsert）
    2. 从 index_basic 表读取所有指数代码
    3. 逐个指数增量同步日线行情
    4. 逐个指数增量同步每日指标（换手率、PE、PB等）
    5. 同步ETF基础信息
    6. 同步ETF基准指数列表

用法:
    from data_sync import init, sync_index_basic, sync_index_daily, ...
    init(db, client)
    sync_index_basic()

入口脚本:
    python test/dataSync.py
"""

import time

from tushare_client import TushareClient
from sqlite_helper import SqliteHelper
from table_definitions import TABLE_DEFINITIONS, generate_ddl


# ============================================================
# 模块级全局变量 —— 由 init() 注入
# ============================================================

_db: SqliteHelper = None
_client: TushareClient = None


def init(db: SqliteHelper, client: TushareClient):
    """注入数据库连接和 Tushare 客户端"""
    global _db, _client
    _db = db
    _client = client


def _check_init():
    """确保 init() 已被调用，否则抛出明确错误"""
    if _db is None or _client is None:
        raise RuntimeError(
            "data_sync 未初始化，请先调用 init(db, client) 注入数据库连接和 Tushare 客户端"
        )


# ============================================================
# 建表
# ============================================================

def _ensure_table(table_name: str):
    """若表不存在，用带注释的 DDL 建表"""
    if _db.table_exists(table_name):
        return

    table_def = TABLE_DEFINITIONS[table_name]
    ddl = generate_ddl(table_def)
    _db.create_table_from_ddl(ddl)
    print(f"[建表] '{table_name}' 创建完成（含字段注释）")


# ============================================================
# 1. 同步指数基本信息（doc_id=94）
# ============================================================

def sync_index_basic():
    """
    下载全市场指数基本信息，upsert 到 index_basic 表
    """
    _check_init()
    table_name = "index_basic"
    print(f"\n{'='*50}")
    print(f"[1/5] 同步指数基本信息 (index_basic)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    df = _client.get_index_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条指数基本信息")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] index_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 2. 同步指数日线行情（doc_id=95）
# ============================================================

def sync_index_daily(codes: list = None, interval: float = 0.15):
    """
    同步指数日线行情到 index_daily 表

    参数:
        codes:    指数代码列表，如 ['000001.SH', '399300.SZ']；
                  为 None 时从 index_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "index_daily"
    print(f"\n{'='*50}")
    print(f"[2/5] 同步指数日线行情 (index_daily)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取指数代码列表
    if codes:
        index_codes = codes
        print(f"[参数] 指定 {len(index_codes)} 个指数代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM index_basic")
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
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载日线数据（有 last_date 则增量，无则全量）
            if last_date:
                df = _client.get_index_daily(ts_code, start_date=last_date)
            else:
                df = _client.get_index_daily(ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志：记录该指数最新 trade_date
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔，避免频率过高
        if i < len(index_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] index_daily 同步完成，共写入 {total_rows} 行")


# ============================================================
# 2b. 同步国际指数日线行情（index_global, doc_id=211）
# ============================================================

def sync_index_global(codes: list = None, interval: float = 0.15):
    """
    同步国际主要指数日线行情到 index_daily 表

    参数:
        codes:    指数代码列表，如 ['SPX', 'IXIC', 'N225']
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "index_daily"
    print(f"\n{'='*50}")
    print(f"[2b] 同步国际指数日线行情 (index_global)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    if not codes:
        print("[跳过] 未指定国际指数代码")
        return

    index_codes = codes
    print(f"[参数] 指定 {len(index_codes)} 个国际指数代码")

    table_def = TABLE_DEFINITIONS[table_name]
    # index_daily 表已有的列
    table_cols = {col.name for col in table_def.columns}
    total_rows = 0

    for i, ts_code in enumerate(index_codes):
        print(f"[{i + 1}/{len(index_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该指数的上次同步日期
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载国际指数数据
            if last_date:
                df = _client.get_index_global(ts_code, start_date=last_date)
            else:
                df = _client.get_index_global(ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # 去掉 index_daily 表中不存在的列（如 swing）
            extra_cols = [c for c in df.columns if c not in table_cols]
            if extra_cols:
                df = df.drop(columns=extra_cols)

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(index_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] 国际指数同步完成，共写入 {total_rows} 行")


# ============================================================
# 2c. 同步外汇基础信息（fx_obasic, doc_id=188）
# ============================================================

def sync_fx_basic():
    """
    下载全量外汇基础信息，upsert 到 fx_basic 表
    """
    _check_init()
    table_name = "fx_basic"
    print(f"\n{'='*50}")
    print(f"[2c] 同步外汇基础信息 (fx_basic)")
    print(f"{'='*50}")

    # 删除旧表后重建（确保 schema 正确）
    _db._conn.execute(f"DROP TABLE IF EXISTS {table_name}")
    _db._conn.commit()
    _ensure_table(table_name)

    df = _client.get_fx_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条外汇基础信息")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] fx_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 2d. 同步外汇日线行情（fx_daily, doc_id=179）
# ============================================================

def sync_fx_daily(codes: list = None, interval: float = 0.15):
    """
    同步外汇日线行情到 fx_daily 表

    参数:
        codes:    外汇代码列表，如 ['USDCNH.FXCM', 'EURUSD.FXCM']；
                  为 None 时从 fx_basic 表读取 classify='FX' 的代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "fx_daily"
    print(f"\n{'='*50}")
    print(f"[2d] 同步外汇日线行情 (fx_daily)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取外汇代码列表
    if codes:
        fx_codes = codes
        print(f"[参数] 指定 {len(fx_codes)} 个外汇代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM fx_basic WHERE classify='FX'")
        except Exception:
            print("[跳过] fx_basic 表不存在或为空，请先同步外汇基础信息")
            return

        if codes_df.empty:
            print("[跳过] fx_basic 表中无 classify='FX' 的外汇代码")
            return

        fx_codes = codes_df["ts_code"].dropna().tolist()
        print(f"[读取] 从 fx_basic 获取 {len(fx_codes)} 个外汇代码")

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(fx_codes):
        print(f"[{i + 1}/{len(fx_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该外汇的上次同步日期
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载日线数据（有 last_date 则增量，无则全量）
            if last_date:
                df = _client.get_fx_daily(ts_code, start_date=last_date)
            else:
                df = _client.get_fx_daily(ts_code, start_date="20000101")

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(fx_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] fx_daily 同步完成，共写入 {total_rows} 行")


# ============================================================
# 3. 同步大盘指数每日指标（doc_id=128）
# ============================================================

def sync_index_dailybasic(codes: list = None, interval: float = 0.15):
    """
    同步大盘指数每日指标（换手率、PE、PB等）到 index_dailybasic 表

    参数:
        codes:    指数代码列表；为 None 时从 index_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "index_dailybasic"
    print(f"\n{'='*50}")
    print(f"[3/5] 同步大盘指数每日指标 (index_dailybasic)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取指数代码列表
    if codes:
        index_codes = codes
        print(f"[参数] 指定 {len(index_codes)} 个指数代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM index_basic")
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
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载每日指标（有 last_date 则增量，无则全量）
            if last_date:
                df = _client.get_index_dailybasic(ts_code, start_date=last_date)
            else:
                df = _client.get_index_dailybasic(ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志：记录该指数最新 trade_date
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔，避免频率过高
        if i < len(index_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] index_dailybasic 同步完成，共写入 {total_rows} 行")


# ============================================================
# 4. 同步ETF基础信息（doc_id=385）
# ============================================================

def sync_etf_basic():
    """
    下载全量ETF基础信息，upsert 到 etf_basic 表
    """
    _check_init()
    table_name = "etf_basic"
    print(f"\n{'='*50}")
    print(f"[4/5] 同步ETF基础信息 (etf_basic)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    df = _client.get_etf_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条ETF基础信息")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] etf_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 5. 同步ETF基准指数列表（doc_id=386）
# ============================================================

def sync_etf_index():
    """
    下载全量ETF基准指数列表，upsert 到 etf_index 表
    """
    _check_init()
    table_name = "etf_index"
    print(f"\n{'='*50}")
    print(f"[5/5] 同步ETF基准指数列表 (etf_index)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    df = _client.get_etf_index()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条ETF基准指数")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] etf_index 同步完成，共 {len(df)} 条")


# ============================================================
# 6. 同步黄金现货基础信息（doc_id=284）
# ============================================================

def sync_sge_basic():
    """
    下载上海黄金交易所现货合约基础信息，upsert 到 sge_basic 表
    """
    _check_init()
    table_name = "sge_basic"
    print(f"\n{'='*50}")
    print(f"[6] 同步黄金现货基础信息 (sge_basic)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    df = _client.get_sge_basic()
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条黄金现货基本信息")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] sge_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 7. 同步现货黄金日行情（doc_id=285）
# ============================================================

def sync_sge_daily(codes: list = None, interval: float = 0.15):
    """
    同步上海黄金交易所现货合约日线行情到 sge_daily 表

    参数:
        codes:    合约代码列表，如 ['Au99.95', 'Au99.99', 'Au(T+D)']；
                  为 None 时从 sge_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "sge_daily"
    print(f"\n{'='*50}")
    print(f"[7] 同步现货黄金日行情 (sge_daily)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取合约代码列表
    if codes:
        sge_codes = codes
        print(f"[参数] 指定 {len(sge_codes)} 个合约代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM sge_basic")
        except Exception:
            print("[跳过] sge_basic 表不存在或为空，请先同步黄金现货基础信息")
            return

        if codes_df.empty:
            print("[跳过] sge_basic 表中无合约代码")
            return

        sge_codes = codes_df["ts_code"].dropna().tolist()
        print(f"[读取] 从 sge_basic 获取 {len(sge_codes)} 个合约代码")

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(sge_codes):
        print(f"[{i + 1}/{len(sge_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该合约的上次同步日期
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载日线数据（有 last_date 则增量，无则全量）
            # 注意：sge_daily 在不传日期参数时，主力合约可能不返回数据，
            # 初次同步必须传 start_date
            if last_date:
                df = _client.get_sge_daily(ts_code, start_date=last_date)
            else:
                df = _client.get_sge_daily(ts_code, start_date="20000101")

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(sge_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] sge_daily 同步完成，共写入 {total_rows} 行")


# ============================================================
# 8. 同步股票基础信息（doc_id=25）
# ============================================================

def sync_stock_basic():
    """
    下载全市场股票基础信息，upsert 到 stock_basic 表
    """
    _check_init()
    table_name = "stock_basic"
    print(f"\n{'='*50}")
    print(f"[8] 同步股票基础信息 (stock_basic)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    df = _client.get_stock_basic(exchange="", list_status="L")
    if df is None or df.empty:
        print("[完成] 无数据")
        return

    print(f"[下载] 获取 {len(df)} 条股票基础信息")

    table_def = TABLE_DEFINITIONS[table_name]
    _db.save_dataframe(df, table_name, if_exists="upsert",
                       primary_keys=table_def.primary_keys)
    print(f"[完成] stock_basic 同步完成，共 {len(df)} 条")


# ============================================================
# 9. 同步股票日线行情（doc_id=27）
# ============================================================

def sync_stock_daily(codes: list = None, interval: float = 0.15):
    """
    同步A股日线行情到 stock_daily 表

    参数:
        codes:    股票代码列表，如 ['000001.SZ', '000002.SZ']；
                  为 None 时从 stock_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "stock_daily"
    print(f"\n{'='*50}")
    print(f"[9] 同步股票日线行情 (stock_daily)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取股票代码列表
    if codes:
        stock_codes = codes
        print(f"[参数] 指定 {len(stock_codes)} 个股票代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM stock_basic")
        except Exception:
            print("[跳过] stock_basic 表不存在或为空，请先同步股票基础信息")
            return

        if codes_df.empty:
            print("[跳过] stock_basic 表中无股票代码")
            return

        stock_codes = codes_df["ts_code"].dropna().tolist()
        print(f"[读取] 从 stock_basic 获取 {len(stock_codes)} 个股票代码")

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(stock_codes):
        print(f"[{i + 1}/{len(stock_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该股票的上次同步日期
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载日线数据（有 last_date 则增量，无则全量）
            if last_date:
                df = _client.get_stock_daily(ts_code, start_date=last_date)
            else:
                df = _client.get_stock_daily(ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(stock_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] stock_daily 同步完成，共写入 {total_rows} 行")


# ============================================================
# 10. 同步股票分钟行情（doc_id=370）
# ============================================================

def sync_stock_mins(codes: list,
                    start_date: str,
                    end_date: str,
                    freq: str = "5min",
                    interval: float = 0.15):
    """
    同步A股分钟行情到 stock_mins 表

    参数:
        codes:      股票代码列表，如 ['600000.SH', '000001.SZ']（必填）
        start_date: 开始日期时间，格式 '2024-01-01 09:00:00'（必填）
        end_date:   结束日期时间，格式 '2025-01-03 19:00:00'（必填）
        freq:       分钟频度（1min/5min/15min/30min/60min），默认5min
        interval:   请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "stock_mins"
    print(f"\n{'='*50}")
    print(f"[10] 同步股票分钟行情 (stock_mins, freq={freq})")
    print(f"{'='*50}")
    print(f"[参数] 时间范围: {start_date} ~ {end_date}")
    print(f"[参数] 股票数量: {len(codes)}")

    _ensure_table(table_name)

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(codes):
        print(f"[{i + 1}/{len(codes)}] {ts_code} ...", end=" ")

        try:
            df = _client.get_stk_mins(ts_code, freq=freq,
                                      start_date=start_date,
                                      end_date=end_date)

            if df is None or df.empty:
                print("无数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            print(f"{len(df)} 条")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] stock_mins 同步完成，共写入 {total_rows} 行")


# ============================================================
# 11. 按日期同步股票1分钟行情（doc_id=370）
# ============================================================

def sync_stock_mins_1min(code_dates: dict, interval: float = 0.15):
    """
    按证券代码+委托日期同步1分钟行情到 stock_mins 表

    参数:
        code_dates: {ts_code: [日期列表]}，
                    如 {'000001.SZ': ['20240103', '20240105'], '600000.SH': ['20240108']}
        interval:   请求间隔（秒）
    """
    _check_init()
    table_name = "stock_mins"
    print(f"\n{'='*50}")
    print(f"[11] 同步股票1分钟行情 (stock_mins, freq=1min, 按交割日期)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    table_def = TABLE_DEFINITIONS[table_name]
    total_dates = sum(len(dates) for dates in code_dates.values())
    print(f"[参数] 证券代码: {len(code_dates)} 个, 委托日期: {total_dates} 个")

    total_rows = 0
    idx = 0

    for ts_code, dates in code_dates.items():
        for date in dates:
            idx += 1
            start_str = f"{date} 09:00:00"
            end_str = f"{date} 19:00:00"
            print(f"[{idx}/{total_dates}] {ts_code} {date} ...", end=" ")

            try:
                df = _client.get_stk_mins(ts_code, freq="1min",
                                          start_date=start_str,
                                          end_date=end_str)

                if df is None or df.empty:
                    print("无数据")
                    continue

                _db.save_dataframe(df, table_name, if_exists="upsert",
                                   primary_keys=table_def.primary_keys)

                print(f"{len(df)} 条")
                total_rows += len(df)

            except Exception as e:
                print(f"失败: {e}")

            time.sleep(interval)

    print(f"\n[完成] stock_mins 1min 同步完成，共写入 {total_rows} 行")


# ============================================================
# 12. 同步复权因子（doc_id=28）
# ============================================================

def sync_adj_factor(codes: list = None, interval: float = 0.15):
    """
    同步股票复权因子到 adj_factor 表

    参数:
        codes:    股票代码列表，如 ['000001.SZ', '600000.SH']；
                  为 None 时从 stock_basic 表读取全部代码
        interval: 请求间隔（秒），避免频率过高
    """
    _check_init()
    table_name = "adj_factor"
    print(f"\n{'='*50}")
    print(f"[12] 同步复权因子 (adj_factor)")
    print(f"{'='*50}")

    _ensure_table(table_name)

    # 获取股票代码列表
    if codes:
        stock_codes = codes
        print(f"[参数] 指定 {len(stock_codes)} 个股票代码")
    else:
        try:
            codes_df = _db.query("SELECT ts_code FROM stock_basic")
        except Exception:
            print("[跳过] stock_basic 表不存在或为空，请先同步股票基础信息")
            return

        if codes_df.empty:
            print("[跳过] stock_basic 表中无股票代码")
            return

        stock_codes = codes_df["ts_code"].dropna().tolist()
        print(f"[读取] 从 stock_basic 获取 {len(stock_codes)} 个股票代码")

    table_def = TABLE_DEFINITIONS[table_name]
    total_rows = 0

    for i, ts_code in enumerate(stock_codes):
        print(f"[{i + 1}/{len(stock_codes)}] {ts_code} ...", end=" ")

        try:
            # 读取该股票的上次同步日期
            last = _db.get_last_sync(table_name, ts_code)
            last_date = last["last_value"] if last and last.get("last_value") else None

            # 下载复权因子（有 last_date 则增量，无则全量）
            if last_date:
                df = _client.get_adj_factor(ts_code=ts_code, start_date=last_date)
            else:
                df = _client.get_adj_factor(ts_code=ts_code)

            if df is None or df.empty:
                print("无新数据")
                continue

            # upsert 入库
            _db.save_dataframe(df, table_name, if_exists="upsert",
                               primary_keys=table_def.primary_keys)

            # 更新增量日志
            new_last = str(df["trade_date"].max())
            _db.update_sync(table_name, ts_code, new_last, len(df))

            print(f"{len(df)} 条 (截止 {new_last})")
            total_rows += len(df)

        except Exception as e:
            print(f"失败: {e}")

        # 请求间隔
        if i < len(stock_codes) - 1:
            time.sleep(interval)

    print(f"\n[完成] adj_factor 同步完成，共写入 {total_rows} 行")




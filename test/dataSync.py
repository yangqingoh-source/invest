"""
指数数据同步入口
==============
从 Tushare 下载指数基本信息、日线行情、每日指标、ETF信息，存入 SQLite。

用法:
    python dataSync.py
"""
import sys
from pathlib import Path

# 将项目根目录加入 sys.path，确保 src 模块可导入
try:
    project_root = str(Path(__file__).resolve().parent.parent)
except NameError:
    import os
    project_root = os.getcwd()
sys.path.insert(0, project_root)

import yaml
import pandas as pd

from src.config.common import CONFIG_PATH
from src.dataStorage.sqlite_helper import SqliteHelper
from src.dataStorage.tushare_client import TushareClient
from src.dataStorage.data_sync import init, sync_index_basic, sync_index_daily, \
    sync_index_global, sync_index_dailybasic, sync_etf_basic, sync_etf_index, \
    sync_sge_basic, sync_sge_daily, sync_fx_basic, sync_fx_daily, sync_stock_basic, \
    sync_stock_daily, sync_stock_mins, sync_stock_mins_1min, sync_adj_factor


# 境内指数 —— 通过 Tushare index_daily 接口获取日线行情
DOMESTIC_INDEX_LIST = pd.DataFrame([
    ("000300.SH",     "沪深300全收益"),
    ("000905.SH",     "中证500全收益"),
    ("000906.SH",     "中证800全收益"),
    ("000852.SH",     "中证1000全收益"),
    ("932000.CSI",    "中证2000全收益"),
    ("399102.SZ",     "创业板综合指数"),
    ("000688.SH",     "科创50"),
    ("Au99.99.SGE",   "上海黄金现货"),
    ("950175.CSI",    "30年国债指数"),
    ("930916.CSI",    "10年国债指数"),
    ("931552.CSI",    "1-3年国债指数"),
], columns=["ts_code", "name"])

# 境外指数 —— 通过 Tushare index_global 接口获取日线行情
GLOBAL_INDEX_LIST = pd.DataFrame([
    ("IXIC",    "纳斯达克"),
    ("SPX",     "标普500"),
    ("N225",    "日经225指数"),
], columns=["ts_code", "name"])

# 黄金现货合约 —— 通过 Tushare sge_daily 接口获取日线行情
SGE_INDEX_LIST = pd.DataFrame([
    ("Au99.99",  "黄金9999"),
    ("Au99.95",  "黄金9995"),
    ("Au(T+D)",  "黄金延期"),
    ("Au100g",   "100克金条"),
    ("mAu(T+D)", "迷你黄金延期"),
    ("iAu99.99", "国际板黄金9999"),
], columns=["ts_code", "name"])


def _load_delivery_codes(excel_path: str) -> list:
    """
    从交割单 Excel 中提取证券代码，并拼接 Tushare 格式（.SH/.SZ）

    返回:
        例如 ['000001.SZ', '600000.SH', ...]
    """
    df = pd.read_excel(excel_path)
    # 证券代码在第4列（index=3），交易市场在第3列（index=2）
    records = df.iloc[:, [2, 3]].dropna()
    codes = []
    for _, row in records.iterrows():
        market = str(row.iloc[0])
        code = str(int(row.iloc[1]))
        # 补齐到6位
        code = code.zfill(6)
        if "上海" in market:
            ts_code = f"{code}.SH"
        elif "深圳" in market:
            ts_code = f"{code}.SZ"
        else:
            continue
        if ts_code not in codes:
            codes.append(ts_code)
    print(f"[交割单] 共提取 {len(codes)} 个不重复的证券代码")
    return codes


def _load_delivery_code_dates(excel_path: str) -> dict:
    """
    从交割单 Excel 中提取 {ts_code: [委托日期列表]}，
    证券代码按交易市场拼接 .SH/.SZ 后缀。

    返回:
        {'000001.SZ': ['20240103', '20240105'], '600000.SH': ['20240108'], ...}
    """
    df = pd.read_excel(excel_path)
    # 列顺序：委托日期(0), 委托时间(1), 交易市场(2), 证券代码(3)
    records = df.iloc[:, [0, 2, 3]].dropna()
    code_dates = {}
    for _, row in records.iterrows():
        date = str(int(row.iloc[0]))
        market = str(row.iloc[1])
        code = str(int(row.iloc[2])).zfill(6)
        if "上海" in market:
            ts_code = f"{code}.SH"
        elif "深圳" in market:
            ts_code = f"{code}.SZ"
        else:
            continue
        if ts_code not in code_dates:
            code_dates[ts_code] = []
        if date not in code_dates[ts_code]:
            code_dates[ts_code].append(date)
    # 排序日期
    for k in code_dates:
        code_dates[k] = sorted(code_dates[k])
    print(f"[交割单] 共提取 {len(code_dates)} 个证券代码，{sum(len(v) for v in code_dates.values())} 个委托日期")
    return code_dates


def main():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    import os
    db_path = cfg["database"]["sqlite_path"]
    base_dir = cfg.get("base_dir", "")
    if base_dir and not os.path.isabs(db_path):
        db_path = os.path.join(base_dir, db_path)

    with SqliteHelper(db_path) as db:
        init(db, TushareClient.from_yaml(CONFIG_PATH))

        # 1. 同步指数基本信息
        #sync_index_basic()

        # 2. 同步境内指数日线行情
        #sync_index_daily(codes=DOMESTIC_INDEX_LIST['ts_code'].tolist())

        # 2b. 同步境外指数日线行情
        #sync_index_global(codes=GLOBAL_INDEX_LIST['ts_code'].tolist())

        # 3. 同步大盘指数每日指标（换手率、PE、PB等）
        #sync_index_dailybasic(codes=DOMESTIC_INDEX_LIST['ts_code'].tolist())

        # 4. 同步ETF基础信息
        #sync_etf_basic()

        # 5. 同步ETF基准指数列表
        #sync_etf_index()

        # 6. 同步黄金现货基础信息
        #sync_sge_basic()

        # 7. 同步现货黄金日行情
        #sync_sge_daily(codes=SGE_INDEX_LIST['ts_code'].tolist())

        # 8. 同步外汇基础信息
        #sync_fx_basic()

        # 9. 同步外汇日线行情
        # 不传 codes 参数，自动从 fx_basic 表取 classify='FX' 的外汇代码
        #sync_fx_daily()

        # 10. 同步股票基础信息
        #sync_stock_basic()

        # 11. 同步股票日线行情
        #sync_stock_daily()  # 默认从 stock_basic 表取全量股票代码，初次同步较慢

        # 12. 同步股票5分钟行情（来自交割单的证券代码）
        #sync_stock_mins(
        #    codes=_load_delivery_codes("D:/code/invest/data/交割单.xlsx"),
        #    start_date="2024-01-01 09:00:00",
        #    end_date="2025-01-03 19:00:00",
        #)

        # 13. 同步股票1分钟行情（按交割单的证券代码+委托日期）
        #sync_stock_mins_1min(
        #    code_dates=_load_delivery_code_dates("D:/code/invest/data/交割单.xlsx"),
        #)

        # 14. 同步复权因子（从 stock_basic 表取全市场正常上市股票）
        sync_adj_factor()

    print(f"\n{'='*50}")
    print("全部同步完成")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()

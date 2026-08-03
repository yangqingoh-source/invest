"""
数据读取工具
===========
从 SQLite 数据库读取已同步的 Tushare 数据，提供常用查询接口。

用法:
    from data_reader import DataReader

    reader = DataReader()
    df = reader.get_index_basic()
    daily = reader.get_index_daily("000001.SH")
"""

import os
import sqlite3
import yaml
import pandas as pd

from config.common import CONFIG_PATH


def _get_db_path() -> str:
    """从配置文件读取数据库路径"""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    base_dir = cfg.get("base_dir", "")
    db_path = cfg["database"]["sqlite_path"]
    if base_dir and not os.path.isabs(db_path):
        db_path = os.path.join(base_dir, db_path)
    return db_path


class DataReader:
    """SQLite 数据库读取器，封装常用查询"""

    def __init__(self, db_path: str = None):
        """
        参数:
            db_path: SQLite 数据库文件路径，默认从 sysConfig.yaml 读取
        """
        if db_path is None:
            db_path = _get_db_path()

        self.db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row

    def close(self):
        """关闭数据库连接"""
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    # ---- 通用查询 ----

    def query(self, sql: str, params: tuple = None) -> pd.DataFrame:
        """执行任意 SQL 查询，返回 DataFrame"""
        return pd.read_sql_query(sql, self._conn, params=params)

    def list_tables(self) -> list:
        """列出数据库中所有表名"""
        sql = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        return [row[0] for row in self._conn.execute(sql).fetchall()]

    def get_row_count(self, table_name: str) -> int:
        """获取表的行数"""
        sql = f"SELECT COUNT(*) FROM {table_name}"
        return self._conn.execute(sql).fetchone()[0]

    def table_schema(self, table_name: str) -> str:
        """查看表的建表语句（含注释）"""
        sql = "SELECT sql FROM sqlite_master WHERE type='table' AND name=?"
        row = self._conn.execute(sql, (table_name,)).fetchone()
        return row["sql"] if row else ""

    # ---- 指数基本信息 ----

    def get_index_basic(self, market: str = None, index_type: str = None) -> pd.DataFrame:
        """
        读取指数基本信息

        参数:
            market:     市场筛选，如 "SSE"（上交所）、"SZSE"（深交所）
            index_type: 指数风格筛选，如 "规模"、"行业"、"主题"
        """
        sql = "SELECT * FROM index_basic WHERE 1=1"
        params = []

        if market:
            sql += " AND market = ?"
            params.append(market)
        if index_type:
            sql += " AND index_type = ?"
            params.append(index_type)

        sql += " ORDER BY ts_code"
        return self.query(sql, tuple(params) if params else None)

    def get_index_by_code(self, ts_code: str) -> dict:
        """
        按指数代码查询基本信息

        返回:
            dict，若不存在返回 None
        """
        sql = "SELECT * FROM index_basic WHERE ts_code = ?"
        row = self._conn.execute(sql, (ts_code,)).fetchone()
        return dict(row) if row else None

    def get_all_index_codes(self) -> list:
        """获取所有指数代码列表"""
        sql = "SELECT ts_code FROM index_basic ORDER BY ts_code"
        return [row["ts_code"] for row in self._conn.execute(sql).fetchall()]

    # ---- 指数日线行情 ----

    def get_index_daily(self,
                        ts_code: str = None,
                        start_date: str = None,
                        end_date: str = None) -> pd.DataFrame:
        """
        读取指数日线行情

        参数:
            ts_code:    指数代码，如 "000001.SH"。为 None 则读取全部
            start_date: 起始日期（YYYYMMDD）
            end_date:   结束日期（YYYYMMDD）
        """
        sql = "SELECT * FROM index_daily WHERE 1=1"
        params = []

        if ts_code:
            sql += " AND ts_code = ?"
            params.append(ts_code)
        if start_date:
            sql += " AND trade_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND trade_date <= ?"
            params.append(end_date)

        sql += " ORDER BY ts_code, trade_date"
        return self.query(sql, tuple(params) if params else None)

    def get_latest_daily(self, ts_code: str, days: int = 30) -> pd.DataFrame:
        """
        获取指定指数最近 N 个交易日的行情

        参数:
            ts_code: 指数代码
            days:    最近交易天数
        """
        sql = (
            "SELECT * FROM index_daily WHERE ts_code = ? "
            "ORDER BY trade_date DESC LIMIT ?"
        )
        return self.query(sql, (ts_code, days))

    def get_daily_by_date(self, trade_date: str) -> pd.DataFrame:
        """
        获取指定交易日所有指数的行情

        参数:
            trade_date: 交易日期（YYYYMMDD）
        """
        sql = "SELECT * FROM index_daily WHERE trade_date = ? ORDER BY ts_code"
        return self.query(sql, (trade_date,))

    # ---- 黄金现货基础信息 ----

    def get_sge_basic(self, ts_code: str = None) -> pd.DataFrame:
        """
        读取上海黄金交易所现货合约基础信息

        参数:
            ts_code: 合约代码筛选，如 'Au99.95'
        """
        sql = "SELECT * FROM sge_basic WHERE 1=1"
        params = []

        if ts_code:
            sql += " AND ts_code = ?"
            params.append(ts_code)

        sql += " ORDER BY ts_code"
        return self.query(sql, tuple(params) if params else None)

    def get_sge_by_code(self, ts_code: str) -> dict:
        """
        按合约代码查询黄金现货基本信息

        返回:
            dict，若不存在返回 None
        """
        sql = "SELECT * FROM sge_basic WHERE ts_code = ?"
        row = self._conn.execute(sql, (ts_code,)).fetchone()
        return dict(row) if row else None

    def get_all_sge_codes(self) -> list:
        """获取所有黄金现货合约代码列表"""
        sql = "SELECT ts_code FROM sge_basic ORDER BY ts_code"
        return [row["ts_code"] for row in self._conn.execute(sql).fetchall()]

    # ---- 现货黄金日行情 ----

    def get_sge_daily(self,
                      ts_code: str = None,
                      start_date: str = None,
                      end_date: str = None) -> pd.DataFrame:
        """
        读取上海黄金交易所现货合约日线行情

        参数:
            ts_code:    合约代码，如 'Au99.99'。为 None 则读取全部
            start_date: 起始日期（YYYYMMDD）
            end_date:   结束日期（YYYYMMDD）
        """
        sql = "SELECT * FROM sge_daily WHERE 1=1"
        params = []

        if ts_code:
            sql += " AND ts_code = ?"
            params.append(ts_code)
        if start_date:
            sql += " AND trade_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND trade_date <= ?"
            params.append(end_date)

        sql += " ORDER BY ts_code, trade_date"
        return self.query(sql, tuple(params) if params else None)

    def get_latest_sge_daily(self, ts_code: str, days: int = 30) -> pd.DataFrame:
        """
        获取指定黄金合约最近 N 个交易日的行情

        参数:
            ts_code: 合约代码
            days:    最近交易天数
        """
        sql = (
            "SELECT * FROM sge_daily WHERE ts_code = ? "
            "ORDER BY trade_date DESC LIMIT ?"
        )
        return self.query(sql, (ts_code, days))

    # ---- 外汇基础信息 ----

    def get_fx_basic(self, ts_code: str = None, classify: str = None) -> pd.DataFrame:
        """
        读取外汇基础信息

        参数:
            ts_code:  外汇代码筛选，如 'USDCNH'
            classify: 分类筛选
        """
        sql = "SELECT * FROM fx_basic WHERE 1=1"
        params = []

        if ts_code:
            sql += " AND ts_code = ?"
            params.append(ts_code)
        if classify:
            sql += " AND classify = ?"
            params.append(classify)

        sql += " ORDER BY ts_code"
        return self.query(sql, tuple(params) if params else None)

    def get_fx_by_code(self, ts_code: str) -> dict:
        """
        按外汇代码查询基本信息

        返回:
            dict，若不存在返回 None
        """
        sql = "SELECT * FROM fx_basic WHERE ts_code = ?"
        row = self._conn.execute(sql, (ts_code,)).fetchone()
        return dict(row) if row else None

    def get_all_fx_codes(self) -> list:
        """获取所有外汇代码列表"""
        sql = "SELECT ts_code FROM fx_basic ORDER BY ts_code"
        return [row["ts_code"] for row in self._conn.execute(sql).fetchall()]

    # ---- 外汇日线行情 ----

    def get_fx_daily(self,
                     ts_code: str = None,
                     start_date: str = None,
                     end_date: str = None) -> pd.DataFrame:
        """
        读取外汇日线行情

        参数:
            ts_code:    外汇代码，如 'USDCNH.FXCM'。为 None 则读取全部
            start_date: 起始日期（YYYYMMDD）
            end_date:   结束日期（YYYYMMDD）
        """
        sql = "SELECT * FROM fx_daily WHERE 1=1"
        params = []

        if ts_code:
            sql += " AND ts_code = ?"
            params.append(ts_code)
        if start_date:
            sql += " AND trade_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND trade_date <= ?"
            params.append(end_date)

        sql += " ORDER BY ts_code, trade_date"
        return self.query(sql, tuple(params) if params else None)

    def get_latest_fx_daily(self, ts_code: str, days: int = 30) -> pd.DataFrame:
        """
        获取指定外汇最近 N 个交易日的行情

        参数:
            ts_code: 外汇代码
            days:    最近交易天数
        """
        sql = (
            "SELECT * FROM fx_daily WHERE ts_code = ? "
            "ORDER BY trade_date DESC LIMIT ?"
        )
        return self.query(sql, (ts_code, days))

    # ---- 概要统计 ----

    def read_table(self, table_name: str, where: str = None,
                   order_by: str = None, limit: int = None) -> pd.DataFrame:
        """
        通用表读取，传入表名即返回 DataFrame

        参数:
            table_name: 表名
            where:      过滤条件（不含 WHERE 关键字），如 "market='SSE'"
            order_by:   排序字段，如 "ts_code DESC"
            limit:      返回行数上限
        """
        sql = f"SELECT * FROM {table_name}"
        params = []

        if where:
            sql += f" WHERE {where}"
        if order_by:
            sql += f" ORDER BY {order_by}"
        if limit:
            sql += f" LIMIT ?"
            params.append(limit)

        return self.query(sql, tuple(params) if params else None)

    def get_summary(self) -> pd.DataFrame:
        """获取数据库各表的概要统计"""
        tables = self.list_tables()
        rows = []
        for t in tables:
            count = self.get_row_count(t)
            rows.append({"table_name": t, "row_count": count})
        return pd.DataFrame(rows)


# ============================================================
# 便捷函数（无需创建 DataReader 实例）
# ============================================================

def read_table(table_name: str, where: str = None,
               order_by: str = None, limit: int = None) -> pd.DataFrame:
    """快捷读取任意表"""
    with DataReader() as reader:
        return reader.read_table(table_name, where=where,
                                 order_by=order_by, limit=limit)


def read_index_basic(market: str = None) -> pd.DataFrame:
    """快捷读取指数基本信息"""
    with DataReader() as reader:
        return reader.get_index_basic(market=market)


def read_index_daily(ts_code: str, start_date: str = None, end_date: str = None) -> pd.DataFrame:
    """快捷读取指数日线行情"""
    with DataReader() as reader:
        return reader.get_index_daily(
            ts_code=ts_code, start_date=start_date, end_date=end_date
        )


# ============================================================
# 命令行入口
# ============================================================

if __name__ == "__main__":
    # 方式1：独立函数，自动管理连接
    from data_reader import read_table

    df = read_table("etf_basic")
    print(df.head())

    df = read_table("etf_basic", where="exchange='SH'", order_by="ts_code", limit=10)
    print(df)

    # 方式2：通过 DataReader 实例
    reader = DataReader()
    df = reader.read_table("index_daily", where="ts_code='000001.SH'", order_by="trade_date DESC")
    print(df.head())
    reader.close()

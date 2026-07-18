"""
表定义注册中心
============
定义需要从 Tushare 同步到 SQLite 的表结构，包括字段注释、主键。

新增表只需在此文件追加一个 TableDef 条目即可。
"""

from dataclasses import dataclass
from typing import Optional


@dataclass
class ColumnDef:
    """列定义"""
    name: str           # 列名
    sql_type: str       # SQLite 类型，如 TEXT, REAL, INTEGER
    comment: str        # 字段注释


@dataclass
class TableDef:
    """表定义"""
    table_name: str                              # SQLite 表名
    columns: list                                # ColumnDef 列表
    primary_keys: list                           # 主键列表
    tushare_api_method: str                      # TushareClient 对应方法名
    tushare_api_params: Optional[dict] = None    # 调用 API 时传入的固定参数
    incremental_column: Optional[str] = None     # 增量更新参考列，None 表示全量
    incremental_api_param: Optional[str] = None  # incremental_column 对应的 API 参数名


# ============================================================
# 所有表的定义 —— 新增表只需在下面追加
# ============================================================

TABLE_DEFINITIONS = {
    # ---- 指数基本信息 ----
    "index_basic": TableDef(
        table_name="index_basic",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "TS指数代码"),
            ColumnDef("name",         "TEXT",    "指数简称"),
            ColumnDef("fullname",     "TEXT",    "指数全称"),
            ColumnDef("market",       "TEXT",    "市场（MSCI/CSI/SSE/SZSE/CICC/SW/OTH）"),
            ColumnDef("publisher",    "TEXT",    "发布方"),
            ColumnDef("index_type",   "TEXT",    "指数风格（综合/规模/行业/主题/风格/策略）"),
            ColumnDef("category",     "TEXT",    "指数类别（股票/债券/商品/其他）"),
            ColumnDef("base_date",    "TEXT",    "基期"),
            ColumnDef("base_point",   "REAL",    "基点"),
            ColumnDef("list_date",    "TEXT",    "发布日期"),
            ColumnDef("weight_rule",  "TEXT",    "加权方式"),
            ColumnDef("desc",         "TEXT",    "指数说明"),
            ColumnDef("exp_date",     "TEXT",    "终止日期"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_index_basic",
    ),

    # ---- 指数日线行情 ----
    "index_daily": TableDef(
        table_name="index_daily",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "指数代码"),
            ColumnDef("trade_date",   "TEXT",    "交易日期（YYYYMMDD）"),
            ColumnDef("open",         "REAL",    "开盘价"),
            ColumnDef("high",         "REAL",    "最高价"),
            ColumnDef("low",          "REAL",    "最低价"),
            ColumnDef("close",        "REAL",    "收盘价"),
            ColumnDef("pre_close",    "REAL",    "昨收价"),
            ColumnDef("change",       "REAL",    "涨跌额"),
            ColumnDef("pct_chg",      "REAL",    "涨跌幅（%）"),
            ColumnDef("vol",          "REAL",    "成交量（手）"),
            ColumnDef("amount",       "REAL",    "成交额（千元）"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_index_daily",
        incremental_column="trade_date",
        incremental_api_param="start_date",
    ),

    # ---- ETF基础信息 (doc_id=385) ----
    "etf_basic": TableDef(
        table_name="etf_basic",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "基金交易代码"),
            ColumnDef("csname",       "TEXT",    "ETF中文简称"),
            ColumnDef("extname",      "TEXT",    "ETF扩位简称（对应交易所简称）"),
            ColumnDef("cname",        "TEXT",    "基金中文全称"),
            ColumnDef("index_code",   "TEXT",    "ETF基准指数代码"),
            ColumnDef("index_name",   "TEXT",    "ETF基准指数中文全称"),
            ColumnDef("setup_date",   "TEXT",    "设立日期（YYYYMMDD）"),
            ColumnDef("list_date",    "TEXT",    "上市日期（YYYYMMDD）"),
            ColumnDef("list_status",  "TEXT",    "存续状态（L上市 D退市 P待上市）"),
            ColumnDef("exchange",     "TEXT",    "交易所（SH上交所 SZ深交所）"),
            ColumnDef("mgr_name",     "TEXT",    "基金管理人简称"),
            ColumnDef("custod_name",  "TEXT",    "基金托管人名称"),
            ColumnDef("mgt_fee",      "REAL",    "基金管理人收取的费用"),
            ColumnDef("etf_type",     "TEXT",    "基金投资通道类型（境内/QDII）"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_etf_basic",
    ),

    # ---- ETF基准指数列表 (doc_id=386) ----
    "etf_index": TableDef(
        table_name="etf_index",
        columns=[
            ColumnDef("ts_code",        "TEXT",    "指数代码"),
            ColumnDef("indx_name",      "TEXT",    "指数全称"),
            ColumnDef("indx_csname",    "TEXT",    "指数简称"),
            ColumnDef("pub_party_name", "TEXT",    "指数发布机构"),
            ColumnDef("pub_date",       "TEXT",    "指数发布日期"),
            ColumnDef("base_date",      "TEXT",    "指数基日"),
            ColumnDef("bp",             "REAL",    "指数基点（点）"),
            ColumnDef("adj_circle",     "TEXT",    "指数成份证券调整周期"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_etf_index",
    ),
}


# ============================================================
# DDL 生成
# ============================================================

def generate_ddl(table_def: TableDef) -> str:
    """
    根据 TableDef 生成带字段注释的 CREATE TABLE DDL

    注释在行首（-- comment），避免被行尾逗号截断。
    存入 sqlite_master.sql 中，可通过 .schema 查看。
    """
    lines = [f"-- {table_def.table_name}: PK = {'/'.join(table_def.primary_keys)}"]
    lines.append(f"CREATE TABLE IF NOT EXISTS {table_def.table_name} (")

    col_lines = []
    for i, col in enumerate(table_def.columns):
        prefix = "    " if i == 0 else "    ,"
        col_lines.append(f"{prefix}{col.name} {col.sql_type}")

    if table_def.primary_keys:
        pk_str = ", ".join(table_def.primary_keys)
        col_lines.append(f"    ,PRIMARY KEY ({pk_str})")

    # 字段注释作为单独的行内注释放在每个字段行末
    # SQLite -- 注释会截断行尾内容，因此注释需要放在独立行或行首
    # 这里直接把注释作为 CREATE TABLE 之前的说明
    full_sql = "\n".join(lines)
    full_sql += "\n" + "\n".join(col_lines) + "\n);"

    # 替换：给每行加注释
    comment_lines = []
    for col in table_def.columns:
        comment_lines.append(f"-- {col.name}: {col.comment}")
    comment_header = "\n".join(comment_lines)

    return comment_header + "\n" + full_sql


def generate_all_ddl() -> str:
    """生成所有表的 DDL"""
    return "\n\n".join(generate_ddl(td) for td in TABLE_DEFINITIONS.values())


if __name__ == "__main__":
    print(generate_all_ddl())

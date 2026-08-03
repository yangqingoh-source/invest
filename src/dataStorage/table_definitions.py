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

    # ---- 大盘指数每日指标 (doc_id=128) ----
    "index_dailybasic": TableDef(
        table_name="index_dailybasic",
        columns=[
            ColumnDef("ts_code",          "TEXT",    "TS指数代码"),
            ColumnDef("trade_date",       "TEXT",    "交易日期（YYYYMMDD）"),
            ColumnDef("total_mv",         "REAL",    "当日总市值（元）"),
            ColumnDef("float_mv",         "REAL",    "当日流通市值（元）"),
            ColumnDef("total_share",      "REAL",    "当日总股本（股）"),
            ColumnDef("float_share",      "REAL",    "当日流通股本（股）"),
            ColumnDef("free_share",       "REAL",    "当日自由流通股本（股）"),
            ColumnDef("turnover_rate",    "REAL",    "换手率"),
            ColumnDef("turnover_rate_f",  "REAL",    "换手率（基于自由流通股本）"),
            ColumnDef("pe",               "REAL",    "市盈率"),
            ColumnDef("pe_ttm",           "REAL",    "市盈率TTM"),
            ColumnDef("pb",               "REAL",    "市净率"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_index_dailybasic",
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

    # ---- 黄金现货基础信息 (doc_id=284) ----
    "sge_basic": TableDef(
        table_name="sge_basic",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "品种代码"),
            ColumnDef("ts_name",      "TEXT",    "品种名称"),
            ColumnDef("trade_type",   "TEXT",    "交易类型"),
            ColumnDef("t_unit",       "REAL",    "交易单位(克/手)"),
            ColumnDef("p_unit",       "REAL",    "报价单位"),
            ColumnDef("min_change",   "REAL",    "最小变动价位"),
            ColumnDef("price_limit",  "REAL",    "每日价格最大波动限制"),
            ColumnDef("min_vol",      "INTEGER", "最小单笔报价量(手)"),
            ColumnDef("max_vol",      "INTEGER", "最大单笔报价量(手)"),
            ColumnDef("trade_mode",   "TEXT",    "交易期限"),
            ColumnDef("margin_rate",  "REAL",    "保证金比例"),
            ColumnDef("liq_rate",     "REAL",    "违约金比例(%)"),
            ColumnDef("trade_time",   "TEXT",    "交易时间"),
            ColumnDef("list_date",    "TEXT",    "上市日期"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_sge_basic",
    ),

    # ---- 现货黄金日行情 (doc_id=285) ----
    "sge_daily": TableDef(
        table_name="sge_daily",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "现货合约代码"),
            ColumnDef("trade_date",   "TEXT",    "交易日（YYYYMMDD）"),
            ColumnDef("close",        "REAL",    "收盘点(元/克)"),
            ColumnDef("open",         "REAL",    "开盘点(元/克)"),
            ColumnDef("high",         "REAL",    "最高点(元/克)"),
            ColumnDef("low",          "REAL",    "最低点(元/克)"),
            ColumnDef("price_avg",    "REAL",    "加权平均价(元/克)"),
            ColumnDef("change",       "REAL",    "涨跌点位(元/克)"),
            ColumnDef("pct_change",   "REAL",    "涨跌幅"),
            ColumnDef("vol",          "REAL",    "成交量(千克)"),
            ColumnDef("amount",       "REAL",    "成交金额(元)"),
            ColumnDef("oi",           "REAL",    "市场持仓"),
            ColumnDef("settle_vol",   "REAL",    "交收量"),
            ColumnDef("settle_dire",  "TEXT",    "持仓方向"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_sge_daily",
        incremental_column="trade_date",
        incremental_api_param="start_date",
    ),

    # ---- 外汇基础信息 (fx_obasic) ----
    "fx_basic": TableDef(
        table_name="fx_basic",
        columns=[
            ColumnDef("ts_code",            "TEXT",    "外汇代码"),
            ColumnDef("name",               "TEXT",    "中文简称"),
            ColumnDef("classify",           "TEXT",    "分类"),
            ColumnDef("exchange",           "TEXT",    "交易商"),
            ColumnDef("min_unit",           "REAL",    "最小交易单位（手）"),
            ColumnDef("max_unit",           "REAL",    "最大单笔交易量（手）"),
            ColumnDef("pip",                "REAL",    "最小变动单位（点）"),
            ColumnDef("pip_cost",           "REAL",    "点值"),
            ColumnDef("traget_spread",      "REAL",    "目标差价"),
            ColumnDef("min_stop_distance",  "REAL",    "最小止损距离（点子）"),
            ColumnDef("trading_hours",      "TEXT",    "交易时间"),
            ColumnDef("break_time",         "TEXT",    "休市时间"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_fx_basic",
    ),

    # ---- 外汇日线行情 (fx_daily, doc_id=179) ----
    "fx_daily": TableDef(
        table_name="fx_daily",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "外汇代码"),
            ColumnDef("trade_date",   "TEXT",    "交易日期（GMT）"),
            ColumnDef("bid_open",     "REAL",    "买入开盘价"),
            ColumnDef("bid_close",    "REAL",    "买入收盘价"),
            ColumnDef("bid_high",     "REAL",    "买入最高价"),
            ColumnDef("bid_low",      "REAL",    "买入最低价"),
            ColumnDef("ask_open",     "REAL",    "卖出开盘价"),
            ColumnDef("ask_close",    "REAL",    "卖出收盘价"),
            ColumnDef("ask_high",     "REAL",    "卖出最高价"),
            ColumnDef("ask_low",      "REAL",    "卖出最低价"),
            ColumnDef("tick_qty",     "INTEGER", "报价笔数"),
            ColumnDef("exchange",     "TEXT",    "交易商"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_fx_daily",
        incremental_column="trade_date",
        incremental_api_param="start_date",
    ),

    # ---- 股票基础信息 (stock_basic, doc_id=25) ----
    "stock_basic": TableDef(
        table_name="stock_basic",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "TS代码"),
            ColumnDef("symbol",       "TEXT",    "股票代码"),
            ColumnDef("name",         "TEXT",    "股票名称"),
            ColumnDef("area",         "TEXT",    "地域"),
            ColumnDef("industry",     "TEXT",    "所属行业"),
            ColumnDef("fullname",     "TEXT",    "股票全称"),
            ColumnDef("enname",       "TEXT",    "英文全称"),
            ColumnDef("cnspell",      "TEXT",    "拼音缩写"),
            ColumnDef("market",       "TEXT",    "市场类型（主板/创业板/科创板/CDR）"),
            ColumnDef("exchange",     "TEXT",    "交易所代码（SSE/SZSE/BSE）"),
            ColumnDef("curr_type",    "TEXT",    "交易货币"),
            ColumnDef("list_status",  "TEXT",    "上市状态（L上市 D退市 G过会未交易 P暂停上市）"),
            ColumnDef("list_date",    "TEXT",    "上市日期"),
            ColumnDef("delist_date",  "TEXT",    "退市日期"),
            ColumnDef("is_hs",        "TEXT",    "是否沪深港通标的（N否 H沪股通 S深股通）"),
            ColumnDef("act_name",     "TEXT",    "实控人名称"),
            ColumnDef("act_ent_type", "TEXT",    "实控人企业性质"),
        ],
        primary_keys=["ts_code"],
        tushare_api_method="get_stock_basic",
    ),

    # ---- 股票日线行情 (daily, doc_id=27) ----
    "stock_daily": TableDef(
        table_name="stock_daily",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "股票代码"),
            ColumnDef("trade_date",   "TEXT",    "交易日期（YYYYMMDD）"),
            ColumnDef("open",         "REAL",    "开盘价"),
            ColumnDef("high",         "REAL",    "最高价"),
            ColumnDef("low",          "REAL",    "最低价"),
            ColumnDef("close",        "REAL",    "收盘价"),
            ColumnDef("pre_close",    "REAL",    "昨收价【除权价】"),
            ColumnDef("change",       "REAL",    "涨跌额"),
            ColumnDef("pct_chg",      "REAL",    "涨跌幅（%）"),
            ColumnDef("vol",          "REAL",    "成交量（手）"),
            ColumnDef("amount",       "REAL",    "成交额（千元）"),
            ColumnDef("ah_vol",       "REAL",    "盘后成交量（手）"),
            ColumnDef("ah_amount",    "REAL",    "盘后成交额（千元）"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_stock_daily",
        incremental_column="trade_date",
        incremental_api_param="start_date",
    ),

    # ---- 股票分钟行情 (stk_mins, doc_id=370) ----
    "stock_mins": TableDef(
        table_name="stock_mins",
        columns=[
            ColumnDef("ts_code",      "TEXT",    "股票代码"),
            ColumnDef("trade_time",   "TEXT",    "交易时间"),
            ColumnDef("open",         "REAL",    "开盘价"),
            ColumnDef("close",        "REAL",    "收盘价"),
            ColumnDef("high",         "REAL",    "最高价"),
            ColumnDef("low",          "REAL",    "最低价"),
            ColumnDef("vol",          "INTEGER", "成交量（股）"),
            ColumnDef("amount",       "REAL",    "成交金额（元）"),
        ],
        primary_keys=["ts_code", "trade_time"],
        tushare_api_method="get_stk_mins",
    ),

    # ---- 复权因子 (adj_factor, doc_id=28) ----
    "adj_factor": TableDef(
        table_name="adj_factor",
        columns=[
            ColumnDef("ts_code",    "TEXT", "股票代码"),
            ColumnDef("trade_date", "TEXT", "交易日期"),
            ColumnDef("adj_factor", "REAL", "复权因子"),
        ],
        primary_keys=["ts_code", "trade_date"],
        tushare_api_method="get_adj_factor",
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

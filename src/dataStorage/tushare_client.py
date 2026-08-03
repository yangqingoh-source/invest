"""
Tushare 数据客户端
==================
封装 tushare API 初始化与常用数据下载方法，统一管理 token 与代理地址。

用法：
    from tushare_client import TushareClient

    client = TushareClient.from_yaml()
    df = client.get_index_basic()                         # 指数基本信息
    df = client.get_index_daily("000001.SH", "20240101")  # 指数日线
"""

import yaml
import pandas as pd
import tushare as ts


class TushareClient:
    """
    Tushare 数据客户端

    支持两种初始化方式：
        1. TushareClient.from_yaml()          — 从 YAML 配置文件加载
        2. TushareClient(token, custom_url)   — 直接传入参数
    """

    def __init__(self, token: str, custom_url: str):
        """
        参数:
            token:      tushare API token
            custom_url: 代理地址（必须，否则无法获取数据）
        """
        self._token = token
        self._custom_url = custom_url
        self._pro = self._init_api()

    # ---- 工厂方法 ----

    @classmethod
    def from_yaml(cls, config_path: str):
        """
        从 YAML 配置文件创建客户端

        参数:
            config_path: 配置文件绝对路径

        返回:
            TushareClient 实例
        """
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)

        token = cfg["tushare"]["token"]
        custom_url = cfg["tushare"]["custom_url"]
        return cls(token, custom_url)

    # ---- 内部方法 ----

    def _init_api(self) -> ts.pro_api:
        """初始化 tushare pro_api，注入自定义代理地址"""
        pro = ts.pro_api(self._token)
        # 注入自定义 API 地址（必须，否则无法获取数据）
        pro._DataApi__token = self._token
        pro._DataApi__http_url = self._custom_url
        return pro

    @property
    def pro(self):
        """获取原始 ts.pro_api 实例，可用于调用未封装的接口"""
        return self._pro

    # ---- 指数日线行情 ----

    def get_index_daily(self,
                        ts_code: str = None,
                        start_date: str = None,
                        end_date: str = None) -> pd.DataFrame:
        """
        下载指数日线行情

        接口文档：https://tushare.pro/document/2?doc_id=95

        参数:
            ts_code:    指数代码，如 '000001.SH'，None 下载全部
            start_date: 起始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.index_daily(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 指数基本信息 ----

    def get_index_basic(self, market: str = None) -> pd.DataFrame:
        """
        下载指数基本信息

        接口文档：https://tushare.pro/document/2?doc_id=94

        参数:
            market: 市场代码（MSCI/CSI/SSE/SZSE/CICC/SW/OTH），
                    None 表示下载全市场

        返回:
            DataFrame，字段：ts_code, name, fullname, market,
            publisher, index_type, category, base_date, base_point,
            list_date, weight_rule, desc, exp_date
        """
        kwargs = {}
        if market:
            kwargs["market"] = market

        df = self._pro.index_basic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

    # ---- ETF基础信息 ----

    def get_etf_basic(self,
                      ts_code: str = None,
                      index_code: str = None,
                      list_status: str = None,
                      exchange: str = None,
                      mgr: str = None) -> pd.DataFrame:
        """
        下载ETF基础信息

        接口文档：https://tushare.pro/document/2?doc_id=385

        参数:
            ts_code:     ETF代码（带.SZ/.SH后缀）
            index_code:  跟踪指数代码
            list_status: 上市状态（L上市 D退市 P待上市）
            exchange:    交易所（SH上交所 SZ深交所）
            mgr:         管理人简称（如 华夏基金）

        返回:
            DataFrame
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if index_code:
            kwargs["index_code"] = index_code
        if list_status:
            kwargs["list_status"] = list_status
        if exchange:
            kwargs["exchange"] = exchange
        if mgr:
            kwargs["mgr"] = mgr

        df = self._pro.etf_basic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

    # ---- 指数每日指标 ----

    def get_index_dailybasic(self,
                             ts_code: str = None,
                             trade_date: str = None,
                             start_date: str = None,
                             end_date: str = None) -> pd.DataFrame:
        """
        下载指数每日指标（含换手率、PE、PB等）

        接口文档：https://tushare.pro/document/2?doc_id=273

        参数:
            ts_code:    指数代码，如 '000300.SH'
            trade_date: 交易日期 YYYYMMDD
            start_date: 起始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame，字段：ts_code, trade_date, total_mv, float_mv,
            total_share, float_share, free_share, turnover_rate,
            turnover_rate_f, pe, pe_ttm, pb
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if trade_date:
            kwargs["trade_date"] = trade_date
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.index_dailybasic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 国际指数日线行情 ----

    def get_index_global(self,
                         ts_code: str = None,
                         start_date: str = None,
                         end_date: str = None) -> pd.DataFrame:
        """
        下载国际主要指数日线行情

        接口文档：https://tushare.pro/document/2?doc_id=211

        参数:
            ts_code:    指数代码，如 'SPX'、'IXIC'、'N225'
            start_date: 起始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame，字段：ts_code, trade_date, open, close,
            high, low, pre_close, change, pct_chg, swing, vol, amount
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.index_global(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 黄金现货基础信息 ----

    def get_sge_basic(self, ts_code: str = None) -> pd.DataFrame:
        """
        下载上海黄金交易所现货合约基础信息

        接口文档：https://tushare.pro/document/2?doc_id=284

        参数:
            ts_code: 合约代码（支持多个，逗号分隔），如 'Au99.95'，None 获取全部

        返回:
            DataFrame，字段：ts_code, ts_name, trade_type, t_unit, p_unit,
            min_change, price_limit, min_vol, max_vol, trade_mode,
            margin_rate, liq_rate, trade_time, list_date
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code

        df = self._pro.sge_basic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

    # ---- 现货黄金日行情 ----

    def get_sge_daily(self,
                      ts_code: str = None,
                      trade_date: str = None,
                      start_date: str = None,
                      end_date: str = None) -> pd.DataFrame:
        """
        下载上海黄金交易所现货合约日线行情

        接口文档：https://tushare.pro/document/2?doc_id=285

        参数:
            ts_code:    合约代码，可通过 sge_basic 获得
            trade_date: 交易日期 YYYYMMDD
            start_date: 起始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame，字段：ts_code, trade_date, close, open, high, low,
            price_avg, change, pct_change, vol, amount, oi, settle_vol, settle_dire
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if trade_date:
            kwargs["trade_date"] = trade_date
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.sge_daily(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 外汇基础信息 ----

    def get_fx_basic(self,
                     ts_code: str = None,
                     exchange: str = None,
                     classify: str = None) -> pd.DataFrame:
        """
        下载外汇基础信息

        接口文档：https://tushare.pro/document/2?doc_id=188

        参数:
            ts_code:  外汇代码，如 'USDCNH'，None 获取全部
            exchange: 交易商
            classify: 分类

        返回:
            DataFrame，字段：ts_code, name, classify, exchange,
            min_unit, max_unit, pip, tradetime
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if exchange:
            kwargs["exchange"] = exchange
        if classify:
            kwargs["classify"] = classify

        df = self._pro.fx_obasic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

    # ---- 外汇日线行情 ----

    def get_fx_daily(self,
                     ts_code: str = None,
                     trade_date: str = None,
                     start_date: str = None,
                     end_date: str = None,
                     exchange: str = None) -> pd.DataFrame:
        """
        下载外汇日线行情

        接口文档：https://tushare.pro/document/2?doc_id=179

        参数:
            ts_code:    外汇代码，如 'USDCNH.FXCM'，None 获取全部
            trade_date: 交易日期 YYYYMMDD（GMT）
            start_date: 起始日期 YYYYMMDD（GMT）
            end_date:   结束日期 YYYYMMDD（GMT）
            exchange:   交易商

        返回:
            DataFrame，字段：ts_code, trade_date, bid_open, bid_close,
            bid_high, bid_low, ask_open, ask_close, ask_high, ask_low,
            tick_qty, exchange
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if trade_date:
            kwargs["trade_date"] = trade_date
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date
        if exchange:
            kwargs["exchange"] = exchange

        df = self._pro.fx_daily(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 股票基础信息 ----

    def get_stock_basic(self,
                        ts_code: str = None,
                        name: str = None,
                        market: str = None,
                        list_status: str = "L",
                        exchange: str = "",
                        is_hs: str = None) -> pd.DataFrame:
        """
        下载股票基础信息

        接口文档：https://tushare.pro/document/2?doc_id=25

        参数:
            ts_code:     TS股票代码
            name:        名称
            market:      市场类别（主板/创业板/科创板/CDR/北交所）
            list_status: 上市状态 L上市 D退市 P暂停上市 G未交易，默认L
            exchange:    交易所 SSE上交所 SZSE深交所 BSE北交所
            is_hs:       是否沪深港通标的，N否 H沪股通 S深股通

        返回:
            DataFrame，字段：ts_code, symbol, name, area, industry,
            fullname, enname, cnspell, market, exchange, curr_type,
            list_status, list_date, delist_date, is_hs, act_name, act_ent_type
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if name:
            kwargs["name"] = name
        if market:
            kwargs["market"] = market
        if list_status:
            kwargs["list_status"] = list_status
        if exchange:
            kwargs["exchange"] = exchange
        if is_hs:
            kwargs["is_hs"] = is_hs

        df = self._pro.stock_basic(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

    # ---- 股票日线行情 ----

    def get_stock_daily(self,
                        ts_code: str = None,
                        trade_date: str = None,
                        start_date: str = None,
                        end_date: str = None) -> pd.DataFrame:
        """
        下载A股日线行情（未复权）

        接口文档：https://tushare.pro/document/2?doc_id=27

        参数:
            ts_code:    股票代码，如 '000001.SZ'
            trade_date: 交易日期 YYYYMMDD
            start_date: 起始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame，字段：ts_code, trade_date, open, high, low,
            close, pre_close, change, pct_chg, vol, amount,
            ah_vol, ah_amount
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if trade_date:
            kwargs["trade_date"] = trade_date
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.daily(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- 股票分钟行情 ----

    def get_stk_mins(self,
                     ts_code: str,
                     freq: str = "5min",
                     start_date: str = None,
                     end_date: str = None) -> pd.DataFrame:
        """
        下载A股分钟行情数据

        接口文档：https://tushare.pro/document/2?doc_id=370

        参数:
            ts_code:    股票代码，如 '600000.SH'（必填）
            freq:       分钟频度（1min/5min/15min/30min/60min），默认5min
            start_date: 开始日期 格式：'2023-08-25 09:00:00'
            end_date:   结束时间 格式：'2023-08-25 19:00:00'

        返回:
            DataFrame，字段：ts_code, trade_time, open, close,
            high, low, vol, amount
        """
        kwargs = {"ts_code": ts_code, "freq": freq}
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.stk_mins(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_time"]).reset_index(drop=True)
        return df

    # ---- 复权因子 ----

    def get_adj_factor(self,
                       ts_code: str = None,
                       trade_date: str = None,
                       start_date: str = None,
                       end_date: str = None) -> pd.DataFrame:
        """
        下载股票复权因子

        接口文档：https://tushare.pro/document/2?doc_id=28

        参数:
            ts_code:    股票代码，如 '000001.SZ'
            trade_date: 交易日期 YYYYMMDD
            start_date: 开始日期 YYYYMMDD
            end_date:   结束日期 YYYYMMDD

        返回:
            DataFrame，字段：ts_code, trade_date, adj_factor
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if trade_date:
            kwargs["trade_date"] = trade_date
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date

        df = self._pro.adj_factor(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
        return df

    # ---- ETF基准指数列表 ----

    def get_etf_index(self,
                      ts_code: str = None,
                      pub_date: str = None,
                      base_date: str = None) -> pd.DataFrame:
        """
        下载ETF基准指数列表

        接口文档：https://tushare.pro/document/2?doc_id=386

        参数:
            ts_code:   指数代码
            pub_date:  发布日期（YYYYMMDD）
            base_date: 指数基期（YYYYMMDD）

        返回:
            DataFrame
        """
        kwargs = {}
        if ts_code:
            kwargs["ts_code"] = ts_code
        if pub_date:
            kwargs["pub_date"] = pub_date
        if base_date:
            kwargs["base_date"] = base_date

        df = self._pro.etf_index(**kwargs)
        if df is not None and not df.empty:
            df = df.sort_values("ts_code").reset_index(drop=True)
        return df

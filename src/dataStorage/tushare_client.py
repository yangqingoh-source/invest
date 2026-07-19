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

"""
华泰证券研报复现：波动率与换手率构造牛熊指标
==============================================
策略核心：
  牛熊指标 = 250日波动率 / 250日均换手率
  该指标与市场走势呈明显负相关（相关系数约-0.66）
  
择时信号（双均线交叉）：
  - 牛熊指标短均线上穿长均线 → 指标上行 → 市场下跌 → 卖出
  - 牛熊指标短均线下穿长均线 → 指标下行 → 市场上涨 → 买入

参考：https://blog.csdn.net/weixin_47911946/article/details/117364728
"""

import numpy as np
import pandas as pd


def compute_bull_bear_indicator(df, vol_window=250, turnover_window=250):
    """
    计算牛熊指标

    参数:
        df: DataFrame, 必须包含列 ['pct_change', 'turnover_rate_f']
        vol_window: 波动率计算窗口（默认250日）
        turnover_window: 换手率均线窗口（默认250日）

    返回:
        DataFrame, 新增列:
            'volatility'      — 历史波动率（收益率滚动标准差）
            'ma_turnover'     — 换手率滚动均值
            'bull_bear'       — 牛熊指标 = volatility / ma_turnover
    """
    df = df.copy()
    # 250日历史波动率：收益率滚动标准差 * sqrt(252) 年化（可选），此处保留日度
    df['volatility'] = df['pct_change'].rolling(window=vol_window, min_periods=1).std()
    # 250日均换手率
    df['ma_turnover'] = df['turnover_rate_f'].rolling(window=turnover_window, min_periods=1).mean()
    # 牛熊指标 = 波动率 / 换手率（研报核心公式）
    df['bull_bear'] = df['volatility'] / df['ma_turnover']
    return df


def dual_ma_signal(df, short_window=20, long_window=60):
    """
    双均线交叉择时信号

    参数:
        df: DataFrame, 必须包含列 ['bull_bear']
        short_window: 短均线窗口（默认20日）
        long_window: 长均线窗口（默认60日）

    返回:
        DataFrame, 新增列:
            'bb_short_ma'  — 牛熊指标短均线
            'bb_long_ma'   — 牛熊指标长均线
            'signal'       — 1=买入, -1=卖出, 0=持仓不变
            'position'     — 持仓状态（0空仓/1满仓）
    """
    df = df.copy()
    df['bb_short_ma'] = df['bull_bear'].rolling(window=short_window, min_periods=1).mean()
    df['bb_long_ma'] = df['bull_bear'].rolling(window=long_window, min_periods=1).mean()

    # 交叉判断：短均线上穿长均线 → 卖出(-1)；下穿长均线 → 买入(1)
    df['signal'] = 0
    # 短均线上穿长均线（金叉）→ 牛熊指标走强 → 市场走弱 → 卖出
    cross_up = (df['bb_short_ma'] > df['bb_long_ma']) & \
               (df['bb_short_ma'].shift(1) <= df['bb_long_ma'].shift(1))
    # 短均线下穿长均线（死叉）→ 牛熊指标走弱 → 市场走强 → 买入
    cross_down = (df['bb_short_ma'] < df['bb_long_ma']) & \
                 (df['bb_short_ma'].shift(1) >= df['bb_long_ma'].shift(1))

    df.loc[cross_up, 'signal'] = -1   # 卖出
    df.loc[cross_down, 'signal'] = 1  # 买入

    # 持仓状态：信号驱动，1=满仓，0=空仓
    df['position'] = df['signal'].replace(0, np.nan).ffill().fillna(0)
    df.loc[df['position'] < 0, 'position'] = 0  # 负仓位置0（仅做多）
    return df


def compute_strategy_returns(df, commission=0.0003):
    """
    计算策略收益

    参数:
        df: DataFrame, 必须包含 ['pct_change', 'position']
        commission: 交易手续费率（默认万三）

    返回:
        DataFrame, 新增列:
            'strategy_ret'   — 策略日收益率
    """
    df = df.copy()
    df['strategy_ret'] = df['position'].shift(1) * df['pct_change'] / 100.0
    # 扣除换仓手续费（仅换仓日）
    trade_day = df['position'].diff().abs() > 0
    df.loc[trade_day, 'strategy_ret'] -= commission
    return df


def backtest(df, vol_window=250, turnover_window=250,
             short_window=20, long_window=60):
    """
    一键回测：计算牛熊指标 + 双均线信号 + 策略收益

    返回:
        result_df: 包含所有中间列和策略收益的DataFrame
        metrics: dict, 回测绩效指标
    """
    df = compute_bull_bear_indicator(df, vol_window, turnover_window)
    df = dual_ma_signal(df, short_window, long_window)
    df = compute_strategy_returns(df)

    # 绩效统计
    total_days = len(df)
    trade_count = int(df['signal'].abs().sum())  # 交易次数
    win_rate = (df.loc[df['signal'] != 0, 'strategy_ret'] > 0).mean() if trade_count > 0 else 0
    cum_ret = (1 + df['strategy_ret']).prod() - 1
    benchmark_ret = (1 + df['pct_change'] / 100.0).prod() - 1
    max_drawdown = (df['strategy_ret'].cumsum().cummax() - df['strategy_ret'].cumsum()).max()

    metrics = {
        '累计收益': f'{cum_ret:.2%}',
        '基准收益': f'{benchmark_ret:.2%}',
        '超额收益': f'{cum_ret - benchmark_ret:.2%}',
        '交易次数': trade_count,
        '胜率': f'{win_rate:.2%}',
        '最大回撤(对数)': f'{max_drawdown:.4f}',
    }
    return df, metrics


# ============================================================
# 示例用法（需准备数据）
# ============================================================
if __name__ == '__main__':
    # 假设已有数据DataFrame，需包含列：
    #   trade_date, close, pct_change, turnover_rate_f
    #
    # 数据可通过 Tushare Pro 获取：
    #   pro = ts.pro_api()
    #   df = pro.index_dailybasic(ts_code='000001.SH', ...)
    #
    # result, m = backtest(df)
    # print(m)
    print('牛熊指标策略模块已加载。调用 backtest(df) 即可运行回测。')

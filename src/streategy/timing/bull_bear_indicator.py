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
    import sys
    import pandas as pd
    # 添加项目 src 目录到路径
    sys.path.insert(0, r'D:\code\invest\src')
    from dataStorage.tushare_client import TushareClient
    from config.common import CONFIG_PATH

    # 1. 读取日线行情 CSV
    df = pd.read_csv(r'D:\code\invest\data\指数日行情.csv')
    df.rename(columns={'pct_chg': 'pct_change'}, inplace=True)

    # 2. 从 Tushare 拉取换手率数据（index_dailybasic）
    ts_code = df['ts_code'].iloc[0]  # '000300.SH'
    start_date = df['trade_date'].min()
    end_date = df['trade_date'].max()

    client = TushareClient.from_yaml(CONFIG_PATH)
    db_df = client.get_index_dailybasic(
        ts_code=ts_code, start_date=start_date, end_date=end_date
    )

    if db_df is not None and not db_df.empty:
        # 只需 turnover_rate_f 列，按 ts_code + trade_date 合并
        db_df = db_df[['ts_code', 'trade_date', 'turnover_rate_f']]
        df = df.merge(db_df, on=['ts_code', 'trade_date'], how='left')
    else:
        print('[警告] 未获取到 index_dailybasic 数据，回测可能因缺少 turnover_rate_f 失败')

    # 3. 回测
    result, m = backtest(df)
    print('===== 回测绩效 =====')
    for k, v in m.items():
        print(f'  {k}: {v}')
    print(f'\n数据行数: {len(result)}')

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
             short_window=20, long_window=60, start_date=None):
    """
    一键回测：计算牛熊指标 + 双均线信号 + 策略收益

    参数:
        df: DataFrame, 必须包含 ['trade_date', 'pct_change', 'turnover_rate_f']
        start_date: 回测起始日期（YYYYMMDD），None 表示全部数据

    返回:
        result_df: 包含所有中间列和策略收益的DataFrame
        metrics: dict, 回测绩效指标
    """
    if start_date is not None:
        df = df[df['trade_date'] >= start_date].copy()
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


def plot_result(df, title='牛熊指标择时策略回测', save_path=None):
    """
    作图：指数净值、牛熊指标、信号、仓位、策略净值

    参数:
        df: backtest 返回的 result DataFrame
        title: 图表标题
        save_path: 图片保存路径，默认 'result/strategy/bull_bear_indicator.png'
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates

    # 配置中文字体
    _cn_fonts = ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei', 'Noto Sans CJK SC']
    _available = {f.name for f in matplotlib.font_manager.fontManager.ttflist}
    _cn_family = next((f for f in _cn_fonts if f in _available), 'sans-serif')
    matplotlib.rcParams['font.sans-serif'] = [_cn_family]
    matplotlib.rcParams['axes.unicode_minus'] = False

    # 日期轴
    if 'trade_date' in df.columns:
        x = pd.to_datetime(df['trade_date'].astype(str), format='%Y%m%d')
    else:
        x = df.index

    # 净值（归一化至起始日=1）
    benchmark_nav = (1 + df['pct_change'] / 100.0).cumprod()
    benchmark_nav /= benchmark_nav.iloc[0]
    strategy_nav = (1 + df['strategy_ret'].fillna(0)).cumprod()
    strategy_nav /= strategy_nav.iloc[0]
    excess_ret = (1 + df['strategy_ret'].fillna(0) - df['pct_change'] / 100.0).cumprod()
    excess_ret /= excess_ret.iloc[0]

    fig, axes = plt.subplots(3, 1, figsize=(16, 12), sharex=True,
                             gridspec_kw={'height_ratios': [2, 1.5, 1]})
    fig.suptitle(title, fontsize=16)

    # ===== 子图1: 指数净值 & 策略净值 =====
    ax1 = axes[0]
    # 仓位背景色
    in_position = df['position'] == 1
    for i, flag in enumerate(in_position):
        if flag:
            ax1.axvspan(x.iloc[i], x.iloc[min(i + 1, len(x) - 1)],
                        alpha=0.08, color='green', lw=0)
    ax1.plot(x, benchmark_nav, label='沪深300净值', color='#E74C3C', linewidth=1.2)
    ax1.plot(x, strategy_nav, label='策略净值', color='#2980B9', linewidth=1.5)
    ax1.set_ylabel('净值')
    ax1.legend(loc='upper left')
    ax1.grid(True, alpha=0.3)

    # ===== 子图2: 牛熊指标 & 双均线 & 买卖信号 =====
    ax2 = axes[1]
    ax2.plot(x, df['bull_bear'], label='牛熊指标', color='#8E44AD', linewidth=0.8, alpha=0.7)
    ax2.plot(x, df['bb_short_ma'], label=f'短均线', color='#E67E22', linewidth=1)
    ax2.plot(x, df['bb_long_ma'], label=f'长均线', color='#2ECC71', linewidth=1)
    # 买卖信号
    buy_mask = df['signal'] == 1
    sell_mask = df['signal'] == -1
    ax2.scatter(x[buy_mask], df.loc[buy_mask, 'bull_bear'],
                marker='^', color='red', s=60, label='买入', zorder=5)
    ax2.scatter(x[sell_mask], df.loc[sell_mask, 'bull_bear'],
                marker='v', color='green', s=60, label='卖出', zorder=5)
    ax2.set_ylabel('牛熊指标')
    ax2.legend(loc='upper left')
    ax2.grid(True, alpha=0.3)

    # ===== 子图3: 超额收益 =====
    ax3 = axes[2]
    ax3.fill_between(x, 1, excess_ret,
                     where=excess_ret >= 1, color='#E74C3C', alpha=0.3, label='正超额')
    ax3.fill_between(x, 1, excess_ret,
                     where=excess_ret < 1, color='#2ECC71', alpha=0.3, label='负超额')
    ax3.plot(x, excess_ret, color='#2C3E50', linewidth=0.8)
    ax3.axhline(y=1, color='black', linewidth=0.5, linestyle='--')
    ax3.set_ylabel('超额收益')
    ax3.legend(loc='upper left')
    ax3.grid(True, alpha=0.3)

    # x 轴格式
    ax3.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'))
    ax3.xaxis.set_major_locator(mdates.MonthLocator(interval=6))
    plt.setp(ax3.xaxis.get_majorticklabels(), rotation=45, ha='right')

    plt.tight_layout()

    # 保存图片
    if save_path is None:
        import os
        from pathlib import Path
        cwd = Path.cwd()
        # 如果当前在 src 子目录下，回退到项目根目录
        if (cwd / 'src').exists():
            project_root = cwd
        elif (cwd.parent / 'src').exists():
            project_root = cwd.parent
        else:
            project_root = cwd
        save_dir = project_root / 'result' / 'strategy' / 'bull_bear_timing'
        os.makedirs(save_dir, exist_ok=True)
        save_path = str(save_dir / 'bull_bear_indicator.png')
    plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close()
    print(f'[图片已保存] {save_path}')


# ============================================================
# 示例用法（需准备数据）
# ============================================================
if __name__ == '__main__':
    import sys
    from dataStorage.data_reader import DataReader

    ts_code = '000300.SH'

    with DataReader() as reader:
        # 1. 从 tushare.db 读取沪深300日线行情
        df = reader.get_index_daily(ts_code=ts_code)
        if df.empty:
            print('[错误] index_daily 表中无数据，退出')
            sys.exit(1)
        df.rename(columns={'pct_chg': 'pct_change'}, inplace=True)

        # 2. 从 tushare.db 读取换手率数据（index_dailybasic 表）
        basic_df = reader.read_table(
            'index_dailybasic',
            where=f"ts_code='{ts_code}'",
            order_by='trade_date'
        )
        if not basic_df.empty:
            basic_df = basic_df[['ts_code', 'trade_date', 'turnover_rate_f']]
            df = df.merge(basic_df, on=['ts_code', 'trade_date'], how='left')
        else:
            print('[警告] index_dailybasic 表中无数据，回测可能因缺少 turnover_rate_f 失败')

    # 3. 只保留必要列，传入回测
    df = df[['trade_date', 'pct_change', 'turnover_rate_f']]
    start_date = '20140101'
    result, m = backtest(df, start_date=start_date)
    print('===== 回测绩效 =====')
    for k, v in m.items():
        print(f'  {k}: {v}')
    print(f'\n数据行数: {len(result)}')

    # 4. 确定项目根目录 & 整理输出数据并导出 Excel
    from pathlib import Path
    cwd = Path.cwd()
    if (cwd / 'src').exists():
        project_root = cwd
    elif (cwd.parent / 'src').exists():
        project_root = cwd.parent
    else:
        project_root = cwd
    strategy_name = 'bull_bear_timing'
    save_dir = project_root / 'result' / 'strategy' / strategy_name
    save_dir.mkdir(parents=True, exist_ok=True)

    out = result[[
        'trade_date', 'pct_change', 'turnover_rate_f',
        'volatility', 'bull_bear', 'bb_short_ma', 'bb_long_ma',
        'signal', 'position', 'strategy_ret'
    ]].copy()
    # 计算净值（归一化至起始日=1）
    out['benchmark_nav'] = (1 + out['pct_change'] / 100.0).cumprod()
    out['benchmark_nav'] /= out['benchmark_nav'].iloc[0]
    out['strategy_nav'] = (1 + out['strategy_ret'].fillna(0)).cumprod()
    out['strategy_nav'] /= out['strategy_nav'].iloc[0]
    out['excess_ret'] = (1 + out['strategy_ret'].fillna(0) - out['pct_change'] / 100.0).cumprod()
    out['excess_ret'] /= out['excess_ret'].iloc[0]

    # 重命名列，方便阅读
    out.rename(columns={
        'trade_date': '交易日期',
        'pct_change': '涨跌幅(%)',
        'turnover_rate_f': '换手率(%)',
        'volatility': '波动率',
        'bull_bear': '牛熊指标',
        'bb_short_ma': '短均线',
        'bb_long_ma': '长均线',
        'signal': '信号(1买/-1卖)',
        'position': '仓位(0/1)',
        'strategy_ret': '策略日收益',
        'benchmark_nav': '基准净值',
        'strategy_nav': '策略净值',
        'excess_ret': '超额收益',
    }, inplace=True)

    excel_path = str(save_dir / 'bull_bear_indicator.xlsx')
    out.to_excel(excel_path, index=False, sheet_name='回测结果')
    print(f'[Excel已保存] {excel_path}')

    # 5. 作图
    plot_result(result, save_path=str(save_dir / 'bull_bear_indicator.png'))

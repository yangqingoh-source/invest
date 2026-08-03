"""
双动量择时策略（Dual Momentum Timing）
========================================
策略核心：
  同时监控短期动量和长期动量，只有两者均为正时才持仓。
  - 短期动量：过去 N1 个交易日的涨跌幅
  - 长期动量：过去 N2 个交易日的涨跌幅（N2 > N1）

择时信号：
  - 短期动量 > 0 且 长期动量 > 0 → 买入/持仓
  - 否则 → 空仓

数据来源：index_daily 表（沪深300: 000300.SH）
"""

import sys
import os
from pathlib import Path

# 将 src 目录加入 sys.path
try:
    src_path = str(Path(__file__).resolve().parent.parent.parent)
except NameError:
    src_path = os.getcwd()
if src_path not in sys.path:
    sys.path.insert(0, src_path)

import numpy as np
import pandas as pd

STRATEGY_NAME = "momentum"


def _get_strategy_dir():
    """获取策略输出目录"""
    cwd = Path.cwd()
    if (cwd / "src").exists():
        root = cwd
    elif (cwd.parent / "src").exists():
        root = cwd.parent
    else:
        root = cwd
    save_dir = root / "result" / "strategy" / STRATEGY_NAME
    save_dir.mkdir(parents=True, exist_ok=True)
    return save_dir


def compute_momentum(df, periods=(20, 60)):
    """
    计算各周期的滚动动量（N日涨跌幅）。

    参数:
        df:      DataFrame, 必须包含 ['trade_date', 'pct_chg']
        periods: 动量周期元组，如 (20, 60) 表示短期/长期

    返回:
        DataFrame, 新增列:
            'mom_N' — N日滚动涨跌幅
    """
    df = df.copy()
    df = df.sort_values("trade_date")

    for p in periods:
        col = f"mom_{p}"
        # 过去 p 日的累计涨跌幅（对数收益率更准确，但简单累加也常用）
        # 使用 pct_chg / 100 的对数：log(1+r) 累加后 exp-1
        log_ret = np.log(1 + df["pct_chg"] / 100.0)
        df[col] = np.exp(log_ret.rolling(window=p, min_periods=1).sum()) - 1

    return df


def generate_signal(df, short_period=20, long_period=60):
    """
    双动量择时信号。

    规则：
      - 短期动量 > 0 且 长期动量 > 0 → position = 1（持仓）
      - 否则 → position = 0（空仓）

    参数:
        df:           DataFrame, 必须包含动量列 (mom_20, mom_60 等)
        short_period: 短期动量周期
        long_period:  长期动量周期

    返回:
        DataFrame, 新增列:
            'position'     — 0=空仓, 1=持仓
            'signal'       — 1=买入, -1=卖出, 0=不变
    """
    df = df.copy()

    short_col = f"mom_{short_period}"
    long_col = f"mom_{long_period}"

    df["position"] = 0
    bull_mask = (df[short_col] > 0) & (df[long_col] > 0)
    df.loc[bull_mask, "position"] = 1

    # 信号：position 变化时触发
    df["signal"] = 0
    pos_shift = df["position"].shift(1).fillna(0)
    buy_mask = (df["position"] == 1) & (pos_shift == 0)
    sell_mask = (df["position"] == 0) & (pos_shift == 1)
    df.loc[buy_mask, "signal"] = 1
    df.loc[sell_mask, "signal"] = -1

    return df


def compute_strategy_returns(df, commission=0.0003):
    """
    计算策略收益率。

    参数:
        df:         DataFrame, 必须包含 ['pct_chg', 'position']
        commission: 交易手续费率（默认万三）

    返回:
        DataFrame, 新增列:
            'strategy_ret' — 策略日收益率
            'benchmark_ret' — 基准日收益率（buy & hold）
    """
    df = df.copy()
    df["benchmark_ret"] = df["pct_chg"] / 100.0
    df["strategy_ret"] = df["position"].shift(1).fillna(0) * df["pct_chg"] / 100.0

    # 扣除换仓手续费
    trade_day = df["position"].diff().abs() > 0
    df.loc[trade_day, "strategy_ret"] -= commission

    return df


def compute_annual_returns(df):
    """
    计算策略和基准的年度收益率。

    返回:
        DataFrame: year, 策略收益率, 基准收益率, 超额收益
    """
    data = df.copy()
    data["year"] = data["trade_date"].astype(str).str[:4]

    annual = data.groupby("year").agg(
        策略收益率=("strategy_ret", lambda r: (1 + r.fillna(0)).prod() - 1),
        基准收益率=("benchmark_ret", lambda r: (1 + r.fillna(0)).prod() - 1),
    ).reset_index()
    annual["超额收益"] = annual["策略收益率"] - annual["基准收益率"]
    return annual.sort_values("year").reset_index(drop=True)


def compute_metrics(df, strategy_col="strategy_ret", benchmark_col="benchmark_ret"):
    """
    计算回测绩效指标。

    返回:
        dict: 各绩效指标
    """
    port_ret = df[strategy_col].dropna()
    bench_ret = df[benchmark_col].dropna()

    if len(port_ret) == 0:
        return {"状态": "无有效收益数据"}

    port_cum = (1 + port_ret).prod() - 1
    bench_cum = (1 + bench_ret).prod() - 1
    n_days = len(port_ret)

    port_ann = (1 + port_cum) ** (252 / n_days) - 1
    bench_ann = (1 + bench_cum) ** (252 / n_days) - 1

    port_vol = port_ret.std() * np.sqrt(252)
    bench_vol = bench_ret.std() * np.sqrt(252)

    rf = 0.025
    port_sharpe = (port_ann - rf) / port_vol if port_vol > 0 else 0
    bench_sharpe = (bench_ann - rf) / bench_vol if bench_vol > 0 else 0

    port_nav = (1 + port_ret).cumprod()
    port_dd = (port_nav.cummax() - port_nav) / port_nav.cummax()
    max_dd = port_dd.max()
    max_dd_date = df.loc[port_dd.idxmax(), "trade_date"] if max_dd > 0 else "-"

    bench_nav = (1 + bench_ret).cumprod()
    bench_dd = (bench_nav.cummax() - bench_nav) / bench_nav.cummax()
    bench_max_dd = bench_dd.max()

    win_rate = (port_ret > 0).mean()
    trade_count = int(df["signal"].abs().sum())

    # 持仓天数占比
    position_ratio = df["position"].mean() if "position" in df.columns else 0

    # 年度收益率
    annual_df = compute_annual_returns(df)
    metric_annual = {}
    for _, row in annual_df.iterrows():
        yr = str(row["year"])
        metric_annual[f"{yr}策略"] = f"{row['策略收益率']:.2%}"
        metric_annual[f"{yr}基准"] = f"{row['基准收益率']:.2%}"
        metric_annual[f"{yr}超额"] = f"{row['超额收益']:.2%}"

    return {
        "累计收益": f"{port_cum:.2%}",
        "基准累计收益": f"{bench_cum:.2%}",
        "超额收益": f"{port_cum - bench_cum:.2%}",
        "年化收益率": f"{port_ann:.2%}",
        "基准年化收益率": f"{bench_ann:.2%}",
        "年化波动率": f"{port_vol:.2%}",
        "夏普比率": f"{port_sharpe:.2f}",
        "基准夏普比率": f"{bench_sharpe:.2f}",
        "最大回撤": f"{max_dd:.2%}",
        "最大回撤日期": str(max_dd_date),
        "基准最大回撤": f"{bench_max_dd:.2%}",
        "胜率(日)": f"{win_rate:.2%}",
        "交易次数": trade_count,
        "持仓天数占比": f"{position_ratio:.1%}",
        "回测天数": n_days,
        **metric_annual,
    }


def plot_result(df, short_period=20, long_period=60, save_path=None):
    """
    作图：净值、动量、信号、仓位

    参数:
        df:           回测结果 DataFrame
        short_period: 短期动量周期
        long_period:  长期动量周期
        save_path:    图片保存路径
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.ticker import FuncFormatter

    _cn_fonts = ["Microsoft YaHei", "SimHei", "WenQuanYi Micro Hei", "Noto Sans CJK SC"]
    _available = {f.name for f in matplotlib.font_manager.fontManager.ttflist}
    _cn_family = next((f for f in _cn_fonts if f in _available), "sans-serif")
    matplotlib.rcParams["font.sans-serif"] = [_cn_family]
    matplotlib.rcParams["axes.unicode_minus"] = False

    df = df.copy()
    x = pd.to_datetime(df["trade_date"].astype(str), format="%Y%m%d")

    bench_nav = (1 + df["benchmark_ret"]).cumprod()
    bench_nav /= bench_nav.iloc[0]
    strategy_nav = (1 + df["strategy_ret"].fillna(0)).cumprod()
    strategy_nav /= strategy_nav.iloc[0]
    excess_nav = strategy_nav / bench_nav

    dd = (strategy_nav.cummax() - strategy_nav) / strategy_nav.cummax()
    bench_dd = (bench_nav.cummax() - bench_nav) / bench_nav.cummax()

    short_col = f"mom_{short_period}"
    long_col = f"mom_{long_period}"

    fig, axes = plt.subplots(3, 1, figsize=(16, 12), sharex=True,
                             gridspec_kw={"height_ratios": [2, 1.5, 1]})
    fig.suptitle(f"双动量择时策略回测 (短期{short_period}日 / 长期{long_period}日)",
                 fontsize=16)

    x_min, x_max = x.iloc[0], x.iloc[-1]

    # ===== 子图1: 净值曲线 =====
    ax1 = axes[0]
    in_position = df["position"] == 1
    for i, flag in enumerate(in_position):
        if flag:
            ax1.axvspan(x.iloc[i], x.iloc[min(i + 1, len(x) - 1)],
                        alpha=0.08, color="green", lw=0)
    ax1.plot(x, bench_nav, label="沪深300净值", color="#E74C3C", linewidth=1.2)
    ax1.plot(x, strategy_nav, label="策略净值", color="#2980B9", linewidth=1.5)
    ax1.set_ylabel("净值")
    ax1.legend(loc="upper left")
    ax1.grid(True, alpha=0.3)
    ax1.tick_params(labelbottom=False)
    ax1.set_xlim(x_min, x_max)

    # ===== 子图2: 短期/长期动量 + 信号 =====
    ax2 = axes[1]
    ax2.plot(x, df[short_col], label=f"短期动量({short_period}日)",
             color="#E67E22", linewidth=1)
    ax2.plot(x, df[long_col], label=f"长期动量({long_period}日)",
             color="#2ECC71", linewidth=1)
    ax2.axhline(y=0, color="black", linewidth=0.5, linestyle="--")
    # 买卖信号
    buy_mask = df["signal"] == 1
    sell_mask = df["signal"] == -1
    ax2.scatter(x[buy_mask], df.loc[buy_mask, short_col],
                marker="^", color="red", s=60, label="买入", zorder=5)
    ax2.scatter(x[sell_mask], df.loc[sell_mask, long_col],
                marker="v", color="green", s=60, label="卖出", zorder=5)
    ax2.set_ylabel("动量(N日涨跌幅)")
    ax2.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.0%}"))
    ax2.legend(loc="upper left")
    ax2.grid(True, alpha=0.3)
    ax2.tick_params(labelbottom=False)
    ax2.set_xlim(x_min, x_max)

    # ===== 子图3: 回撤 =====
    ax3 = axes[2]
    ax3.fill_between(x, 0, -dd, color="#E74C3C", alpha=0.35, label="策略回撤")
    ax3.plot(x, -dd, color="#C0392B", linewidth=0.6)
    ax3.fill_between(x, 0, -bench_dd, color="#2980B9", alpha=0.20, label="基准回撤")
    ax3.plot(x, -bench_dd, color="#2471A3", linewidth=0.6)
    ax3.set_ylabel("回撤")
    ax3.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.0%}"))
    ax3.legend(loc="lower left")
    ax3.grid(True, alpha=0.3)
    ax3.set_xlim(x_min, x_max)

    ax3.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax3.xaxis.set_major_locator(mdates.YearLocator())
    plt.setp(ax3.xaxis.get_majorticklabels(), rotation=0, ha="center", fontsize=9)

    plt.tight_layout()

    if save_path is None:
        save_path = str(_get_strategy_dir() / "momentum.png")
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"[图片已保存] {save_path}")


def backtest(short_period=20, long_period=60, start_date=None):
    """
    一键回测：加载数据 → 计算动量 → 生成信号 → 计算收益

    参数:
        short_period: 短期动量周期（日）
        long_period:  长期动量周期（日）
        start_date:   回测起始日期（YYYYMMDD），None 表示全部数据

    返回:
        result_df: 包含所有中间列和策略收益的 DataFrame
        metrics:   绩效指标 dict
    """
    from dataStorage.data_reader import DataReader

    ts_code = "000300.SH"

    print("=" * 55)
    print("  双动量择时策略回测 — 沪深300")
    print(f"  短期动量: {short_period}日  |  长期动量: {long_period}日")
    print("=" * 55)

    print(f"\n[1] 加载 {ts_code} 日线数据...")
    with DataReader() as reader:
        df = reader.get_index_daily(ts_code=ts_code)
        if df.empty:
            raise RuntimeError(f"index_daily 表中无 {ts_code} 数据")

    df = df[["trade_date", "pct_chg"]].copy()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values("trade_date")
    print(f"  共 {len(df)} 条记录")

    if start_date is not None:
        df = df[df["trade_date"] >= start_date].copy()
        print(f"  回测起始日期: {start_date}，剩余 {len(df)} 条")

    print(f"\n[2] 计算动量 (短期{short_period}日 / 长期{long_period}日)...")
    df = compute_momentum(df, periods=(short_period, long_period))

    print(f"\n[3] 生成双动量择时信号...")
    df = generate_signal(df, short_period=short_period, long_period=long_period)

    print(f"\n[4] 计算策略收益...")
    df = compute_strategy_returns(df)

    print(f"\n[5] 绩效评估:")
    metrics = compute_metrics(df)
    print("-" * 55)
    for k, v in metrics.items():
        print(f"  {k}: {v}")
    print("-" * 55)

    print(f"\n[6] 年度收益率:")
    annual_df = compute_annual_returns(df)
    print(f"  {'年份':<6} {'策略':>10} {'基准':>10} {'超额':>10}")
    print(f"  {'-' * 38}")
    for _, row in annual_df.iterrows():
        print(f"  {row['year']:<6} {row['策略收益率']:>10.2%} "
              f"{row['基准收益率']:>10.2%} {row['超额收益']:>10.2%}")

    # 动量统计
    short_col = f"mom_{short_period}"
    long_col = f"mom_{long_period}"
    print(f"\n  短期动量均值: {df[short_col].mean():.2%}, "
          f"中位数: {df[short_col].median():.2%}")
    print(f"  长期动量均值: {df[long_col].mean():.2%}, "
          f"中位数: {df[long_col].median():.2%}")

    return df, metrics, annual_df


# ============================================================
# 主入口
# ============================================================
if __name__ == "__main__":
    SHORT_PERIOD = 20
    LONG_PERIOD = 60
    START_DATE = "20140101"

    result, metrics, annual_df = backtest(
        short_period=SHORT_PERIOD,
        long_period=LONG_PERIOD,
        start_date=START_DATE,
    )

    save_dir = _get_strategy_dir()
    print(f"\n[导出] 策略结果目录: {save_dir}")

    short_col = f"mom_{SHORT_PERIOD}"
    long_col = f"mom_{LONG_PERIOD}"

    # ---- 整理输出 ----
    out = result[[
        "trade_date", "pct_chg",
        short_col, long_col,
        "position", "signal",
        "strategy_ret", "benchmark_ret",
    ]].copy()

    # 净值
    out["strategy_nav"] = (1 + out["strategy_ret"].fillna(0)).cumprod()
    out["strategy_nav"] /= out["strategy_nav"].iloc[0]
    out["benchmark_nav"] = (1 + out["benchmark_ret"]).cumprod()
    out["benchmark_nav"] /= out["benchmark_nav"].iloc[0]
    out["excess_nav"] = out["strategy_nav"] / out["benchmark_nav"]
    strat_dd = (out["strategy_nav"].cummax() - out["strategy_nav"]) / out["strategy_nav"].cummax()
    bench_dd = (out["benchmark_nav"].cummax() - out["benchmark_nav"]) / out["benchmark_nav"].cummax()
    out["strategy_dd"] = strat_dd.values
    out["benchmark_dd"] = bench_dd.values

    out.rename(columns={
        "trade_date": "交易日期",
        "pct_chg": "涨跌幅(%)",
        short_col: f"短期动量({SHORT_PERIOD}日)",
        long_col: f"长期动量({LONG_PERIOD}日)",
        "position": "仓位(0/1)",
        "signal": "信号(1买/-1卖)",
        "strategy_ret": "策略日收益",
        "benchmark_ret": "基准日收益",
        "strategy_nav": "策略净值",
        "benchmark_nav": "基准净值",
        "excess_nav": "超额净值",
        "strategy_dd": "策略回撤",
        "benchmark_dd": "基准回撤",
    }, inplace=True)

    # ---- 写入 Excel ----
    excel_path = str(save_dir / "momentum.xlsx")
    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        out.to_excel(writer, sheet_name="回测结果", index=False)
        annual_df.rename(columns={"year": "年份"}).to_excel(
            writer, sheet_name="年度收益率", index=False
        )
        pd.DataFrame([metrics]).to_excel(writer, sheet_name="绩效指标", index=False)
    print(f"[Excel已保存] {excel_path}")

    # ---- 作图 ----
    plot_result(
        result,
        short_period=SHORT_PERIOD,
        long_period=LONG_PERIOD,
        save_path=str(save_dir / "momentum.png"),
    )

    print("\n回测完成!")

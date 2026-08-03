"""
波动率倒数资产配置策略
====================
策略核心：
  以各资产的历史波动率倒数作为权重进行资产配置。
  波动率越低的资产，配置权重越高；波动率越高的资产，配置权重越低。

  权重公式：
    w_i = (1/σ_i) / Σ(1/σ_j)

  其中 σ_i 为资产 i 在过去 N 日的年化波动率（收益率标准差 × √252）。

资产池：
  - 境内：沪深300全收益、创业板综合指数、上海黄金现货、30年国债指数
  - 境外：纳斯达克、标普500（已通过 USDCNH 汇率调整为人民币计价收益率）

数据来源：D:\code\sharedData\tushare.db  (index_daily 表 + fx_daily 表)
"""

import sys
from pathlib import Path

# 将 src 目录加入 sys.path，确保 dataStorage 等模块可导入
try:
    src_path = str(Path(__file__).resolve().parent.parent.parent)
except NameError:
    import os
    src_path = os.getcwd()
if src_path not in sys.path:
    sys.path.insert(0, src_path)

import numpy as np
import pandas as pd

# ---- 资产池定义 ----
DOMESTIC_ASSETS = [
    ("000300.SH",   "沪深300全收益"),
    ("399102.SZ",   "创业板综合指数"),
    ("Au99.99",     "黄金9999"),
    ("950175.CSI",  "30年国债指数"),
]

GLOBAL_ASSETS = [
    ("IXIC",  "纳斯达克"),
    ("SPX",   "标普500"),
]

ALL_ASSETS = DOMESTIC_ASSETS + GLOBAL_ASSETS
GLOBAL_ASSET_CODES = [code for code, _ in GLOBAL_ASSETS]
STRATEGY_NAME = "inverse_volatility"


def load_fx_data(reader):
    """
    从 fx_daily 表加载美元兑人民币(USDCNH.FXCM)汇率数据，
    计算汇率日收益率。

    返回:
        fx_df: DataFrame，含 trade_date 和 fx_return 两列；
               数据不可用时返回 None
    """
    fx_df = reader.get_fx_daily(ts_code="USDCNH.FXCM")
    if fx_df.empty:
        print("[警告] fx_daily 表中无 USDCNH.FXCM 数据，跳过汇率调整")
        return None

    fx_df = fx_df[["trade_date", "ask_close"]].copy()
    fx_df["trade_date"] = fx_df["trade_date"].astype(str)
    fx_df = fx_df.sort_values("trade_date")
    fx_df["fx_return"] = fx_df["ask_close"].pct_change()
    fx_df = fx_df.dropna(subset=["fx_return"])
    print(f"  汇率数据(USDCNH): {len(fx_df)} 条日收益率记录")
    return fx_df[["trade_date", "fx_return"]]


def apply_fx_adjustment(df, fx_df):
    """
    对境外资产(GLOBAL_ASSETS)应用汇率调整，将收盘价和收益率转换为人民币计价。

    调整公式: 汇率调整后收盘价 = 原收盘价 × (1 + 汇率日收益率)

    参数:
        df:    资产日线数据，含 trade_date, ts_code, close, pct_chg 列
        fx_df: 汇率收益率数据，含 trade_date, fx_return 列

    返回:
        调整后的 DataFrame
    """
    if fx_df is None:
        return df

    df = df.merge(fx_df, on="trade_date", how="left")

    # 对境外资产：调整收盘价
    fx_mask = df["ts_code"].isin(GLOBAL_ASSET_CODES) & df["fx_return"].notna()
    df.loc[fx_mask, "close"] = df.loc[fx_mask, "close"] * (1 + df.loc[fx_mask, "fx_return"])

    # 重新计算境外资产的 pct_chg（基于调整后的收盘价）
    for code in GLOBAL_ASSET_CODES:
        code_mask = df["ts_code"] == code
        if not code_mask.any():
            continue
        sorted_idx = df.loc[code_mask].sort_values("trade_date").index
        df.loc[sorted_idx, "pct_chg"] = df.loc[sorted_idx, "close"].pct_change() * 100

    # 删除辅助列，去掉 pct_chg 为 NaN 的行（每个资产首日）
    df = df.drop(columns=["fx_return"])
    df = df.dropna(subset=["pct_chg"])

    print(f"  汇率调整完成，调整后 {len(df)} 条记录")
    return df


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


def load_asset_data(reader, asset_list):
    """从数据库加载所有资产的日线数据"""
    frames = []
    for ts_code, name in asset_list:
        df = reader.get_index_daily(ts_code=ts_code)
        if df.empty:
            print(f"[警告] {ts_code} ({name}) 无数据，跳过")
            continue
        df = df[["trade_date", "ts_code", "pct_chg", "close"]].copy()
        df["name"] = name
        df["trade_date"] = df["trade_date"].astype(str)
        frames.append(df)
        print(f"  {ts_code} ({name}): {len(df)} 条记录")

    if not frames:
        raise RuntimeError("没有加载到任何资产数据，请先运行 dataSync.py 同步数据")

    result = pd.concat(frames, ignore_index=True)
    result["trade_date"] = result["trade_date"].astype(str)
    return result


def compute_inverse_vol_weights(df, lookback=60, rebalance_freq="M"):
    """计算波动率倒数权重"""
    df = df.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")

    daily_ret = df.pivot_table(
        index="trade_date", columns="ts_code", values="pct_chg"
    ) / 100.0

    rolling_vol = daily_ret.rolling(window=lookback, min_periods=lookback // 2).std() * np.sqrt(252)

    anchor_map = {"M": "ME", "W": "W-FRI"}
    if rebalance_freq not in anchor_map:
        raise ValueError(f"不支持的再平衡频率: {rebalance_freq}")

    # 获取锚点日期（月度月末 / 周度周五），并映射到最近的后续交易日
    anchor_dates = rolling_vol.resample(anchor_map[rebalance_freq]).last().index
    valid_dates = rolling_vol.index
    rebalance_dates = []
    for d in anchor_dates:
        mask = valid_dates <= d
        if mask.any():
            rebalance_dates.append(valid_dates[mask][-1])

    weights_list = []
    for date in rebalance_dates:
        vol_row = rolling_vol.loc[date].dropna()
        if len(vol_row) < 2:
            continue

        inv_vol = 1.0 / vol_row
        weights = inv_vol / inv_vol.sum()

        for ts_code, w in weights.items():
            name_map = dict(ALL_ASSETS)
            weights_list.append({
                "trade_date": date.strftime("%Y%m%d"),
                "ts_code": ts_code,
                "name": name_map.get(ts_code, ts_code),
                "weight": w,
                "volatility": vol_row[ts_code],
            })

    weights_df = pd.DataFrame(weights_list)
    if weights_df.empty:
        raise RuntimeError("未能计算出任何权重，可能数据不足")

    print(f"\n权重计算结果: {len(weights_df)} 条，"
          f"{weights_df['trade_date'].nunique()} 个再平衡日")
    return weights_df


def compute_portfolio_returns(df, weights_df):
    """
    计算组合收益，同时返回每日各资产持仓权重

    返回:
        port_df:         组合收益 (trade_date, portfolio_ret, benchmark_ret)
        daily_w:         每日各资产权重 (trade_date, ts_code, name, weight)
        turnover:        每次再平衡的换手率 (trade_date, turnover)
        trade_detail:    每次再平衡的买卖明细 (trade_date, ts_code, name,
                          prev_weight, new_weight, weight_change, direction)
    """
    df = df.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")

    daily_ret = df.pivot_table(
        index="trade_date", columns="ts_code", values="pct_chg"
    ) / 100.0

    # 再平衡日权重
    weights_pivot = weights_df.pivot_table(
        index="trade_date", columns="ts_code", values="weight"
    )
    weights_pivot.index = pd.to_datetime(weights_pivot.index, format="%Y%m%d")

    # 前向填充到每个交易日
    all_dates = daily_ret.index.sort_values()
    weights_aligned = weights_pivot.reindex(all_dates).ffill()

    # 组合收益率
    common_cols = daily_ret.columns.intersection(weights_aligned.columns)
    portfolio_ret = (daily_ret[common_cols] * weights_aligned[common_cols]).sum(axis=1)
    benchmark_ret = daily_ret[common_cols].mean(axis=1)

    # 每日权重 → 长表
    daily_w_list = []
    for date in all_dates:
        if date not in weights_aligned.index:
            continue
        row = weights_aligned.loc[date]
        if row.isna().all():
            continue
        for ts_code in common_cols:
            w = row[ts_code]
            if pd.isna(w):
                continue
            daily_w_list.append({
                "trade_date": date.strftime("%Y%m%d"),
                "ts_code": ts_code,
                "weight": w,
            })

    port_df = pd.DataFrame({
        "trade_date": all_dates.strftime("%Y%m%d"),
        "portfolio_ret": portfolio_ret.values,
        "benchmark_ret": benchmark_ret.values,
    })

    daily_w = pd.DataFrame(daily_w_list)
    # 添加 name 列
    name_map = dict(ALL_ASSETS)
    daily_w["name"] = daily_w["ts_code"].map(name_map)

    # 计算每次再平衡的换手率 & 买卖明细
    turnover_list = []
    trade_detail_list = []
    reb_dates = weights_pivot.index.sort_values()
    prev_w = None
    for date in reb_dates:
        cur_w = weights_pivot.loc[date].dropna()
        if prev_w is not None:
            common = cur_w.index.intersection(prev_w.index)
            if len(common) > 0:
                # 换手率
                to = abs(cur_w[common] - prev_w[common]).sum() / 2
                turnover_list.append({
                    "trade_date": date.strftime("%Y%m%d"),
                    "turnover": to,
                })
                # 每资产买卖明细
                for ts_code in common:
                    diff = cur_w[ts_code] - prev_w[ts_code]
                    if abs(diff) < 0.0005:
                        continue  # 忽略极小变化
                    name_map = dict(ALL_ASSETS)
                    trade_detail_list.append({
                        "trade_date": date.strftime("%Y%m%d"),
                        "ts_code": ts_code,
                        "name": name_map.get(ts_code, ts_code),
                        "prev_weight": round(prev_w[ts_code], 6),
                        "new_weight": round(cur_w[ts_code], 6),
                        "weight_change": round(diff, 6),
                        "direction": "买入" if diff > 0 else "卖出",
                    })
        prev_w = cur_w

    turnover_df = pd.DataFrame(turnover_list)
    trade_detail_df = pd.DataFrame(trade_detail_list)

    return port_df, daily_w, turnover_df, trade_detail_df


def compute_metrics(port_df, turnover_df=None, rebalance_freq="M"):
    """计算策略绩效指标"""
    port_ret = port_df["portfolio_ret"].dropna()
    bench_ret = port_df["benchmark_ret"].dropna()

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
    max_dd_date = port_df.loc[port_dd.idxmax(), "trade_date"] if max_dd > 0 else "-"

    bench_nav = (1 + bench_ret).cumprod()
    bench_dd = (bench_nav.cummax() - bench_nav) / bench_nav.cummax()
    bench_max_dd = bench_dd.max()

    win_rate = (port_ret > 0).mean()

    # 平均换手率
    avg_turnover = turnover_df["turnover"].mean() if turnover_df is not None and len(turnover_df) > 0 else 0
    annual_factor = 52 if rebalance_freq == "W" else 12

    return {
        "累计收益": f"{port_cum:.2%}",
        "基准累计收益(等权)": f"{bench_cum:.2%}",
        "超额收益": f"{port_cum - bench_cum:.2%}",
        "年化收益率": f"{port_ann:.2%}",
        "年化波动率": f"{port_vol:.2%}",
        "夏普比率": f"{port_sharpe:.2f}",
        "基准夏普比率": f"{bench_sharpe:.2f}",
        "最大回撤": f"{max_dd:.2%}",
        "最大回撤日期": str(max_dd_date),
        "基准最大回撤": f"{bench_max_dd:.2%}",
        "胜率(日)": f"{win_rate:.2%}",
        "年均换手率": f"{avg_turnover * annual_factor:.2f}次",
        "回测天数": n_days,
        "再平衡次数": len(turnover_df) if turnover_df is not None else 0,
    }


def plot_result(port_df, weights_df, daily_w, turnover_df, metrics, save_path=None):
    """
    策略回测图：净值 & 信号 / 仓位权重 / 操作(换手率) / 回撤 + 绩效表

    参数:
        port_df:     组合收益 DataFrame
        weights_df:  再平衡日权重
        daily_w:     每日各资产权重（长表）
        turnover_df: 每次再平衡的换手率
        metrics:     绩效指标 dict
        save_path:   图片保存路径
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

    # ---- 数据准备 ----
    port_df = port_df.copy()
    port_df["date"] = pd.to_datetime(port_df["trade_date"], format="%Y%m%d")
    x = port_df["date"]

    port_nav = (1 + port_df["portfolio_ret"].fillna(0)).cumprod()
    port_nav /= port_nav.iloc[0]
    bench_nav = (1 + port_df["benchmark_ret"].fillna(0)).cumprod()
    bench_nav /= bench_nav.iloc[0]
    excess_nav = port_nav / bench_nav

    dd = (port_nav.cummax() - port_nav) / port_nav.cummax()
    bench_dd = (bench_nav.cummax() - bench_nav) / bench_nav.cummax()

    fig = plt.figure(figsize=(18, 14))
    gs = fig.add_gridspec(4, 1, height_ratios=[2, 1.5, 0.8, 1],
                          hspace=0.08, left=0.06, right=0.98, top=0.94, bottom=0.06)
    fig.suptitle("波动率倒数资产配置策略回测", fontsize=18, fontweight="bold", y=0.97)

    x_min, x_max = x.iloc[0], x.iloc[-1]

    # ===== 子图1: 净值曲线 + 相对强弱 =====
    ax1 = fig.add_subplot(gs[0])
    ax1.plot(x, port_nav, label="波动率倒数组合", color="#2980B9", linewidth=1.5, zorder=3)
    ax1.plot(x, bench_nav, label="等权基准", color="#E74C3C", linewidth=1.2, alpha=0.7, zorder=2)
    ax1.set_ylabel("净值", fontsize=11)
    ax1.legend(loc="upper left", fontsize=9, framealpha=0.8)
    ax1.grid(True, alpha=0.25)
    ax1.tick_params(labelbottom=False)

    # 右轴：相对强弱
    ax1b = ax1.twinx()
    ax1b.fill_between(x, 1, excess_nav, where=excess_nav >= 1,
                      color="#27AE60", alpha=0.10, label="跑赢基准")
    ax1b.fill_between(x, 1, excess_nav, where=excess_nav < 1,
                      color="#E74C3C", alpha=0.10, label="跑输基准")
    ax1b.set_ylabel("超额净值", fontsize=10, color="#7F8C8D")
    ax1b.tick_params(axis="y", labelcolor="#7F8C8D", labelsize=8)
    ax1.set_xlim(x_min, x_max)

    # ===== 子图2: 仓位权重（堆叠面积图）=====
    ax2 = fig.add_subplot(gs[1])

    # 用每日权重画堆叠图（降采样到月度避免太密）
    weights_plot = daily_w.pivot_table(
        index="trade_date", columns="name", values="weight"
    )
    weights_plot.index = pd.to_datetime(weights_plot.index, format="%Y%m%d")
    col_order = weights_plot.mean().sort_values(ascending=False).index.tolist()
    weights_plot = weights_plot[col_order]
    weights_monthly = weights_plot.resample("ME").last()

    colors = ["#2980B9", "#E74C3C", "#27AE60", "#F39C12", "#8E44AD",
              "#1ABC9C", "#E67E22", "#2C3E50"]
    ax2.stackplot(weights_monthly.index, *[weights_monthly[c] for c in col_order],
                  labels=col_order, colors=colors[:len(col_order)], alpha=0.85)
    ax2.set_ylabel("仓位", fontsize=11)
    ax2.set_ylim(0, 1)
    ax2.legend(loc="upper left", fontsize=7.5, ncol=4, framealpha=0.7)
    ax2.grid(True, alpha=0.25, axis="y")
    ax2.tick_params(labelbottom=False)
    ax2.set_xlim(x_min, x_max)

    # 再平衡日竖线
    if turnover_df is not None and len(turnover_df) > 0:
        reb_dates = pd.to_datetime(turnover_df["trade_date"], format="%Y%m%d")
        for d in reb_dates:
            ax2.axvline(x=d, color="gray", linewidth=0.3, alpha=0.3)

    # ===== 子图3: 操作（换手率柱状图）=====
    ax3 = fig.add_subplot(gs[2])
    if turnover_df is not None and len(turnover_df) > 0:
        t_dates = pd.to_datetime(turnover_df["trade_date"], format="%Y%m%d")
        colors_bar = ["#E74C3C" if v > 0.3 else "#2980B9" for v in turnover_df["turnover"]]
        ax3.bar(t_dates, turnover_df["turnover"], width=20, color=colors_bar, alpha=0.7)
        ax3.axhline(y=0.3, color="#E74C3C", linewidth=0.6, linestyle="--", alpha=0.4)
        ax3.set_ylabel("换手率", fontsize=11)
        ax3.legend(["高换手阈值(30%)"], loc="upper left", fontsize=8, framealpha=0.6)
    else:
        ax3.text(0.5, 0.5, "无换手数据", transform=ax3.transAxes, ha="center", va="center")
    ax3.grid(True, alpha=0.25, axis="y")
    ax3.tick_params(labelbottom=False)
    ax3.set_xlim(x_min, x_max)

    # ===== 子图4: 回撤 =====
    ax4 = fig.add_subplot(gs[3])
    ax4.fill_between(x, 0, -dd, color="#E74C3C", alpha=0.35, label="组合回撤")
    ax4.plot(x, -dd, color="#C0392B", linewidth=0.6)
    ax4.fill_between(x, 0, -bench_dd, color="#2980B9", alpha=0.20, label="基准回撤")
    ax4.plot(x, -bench_dd, color="#2471A3", linewidth=0.6)
    ax4.set_ylabel("回撤", fontsize=11)
    ax4.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.0%}"))
    ax4.legend(loc="lower left", fontsize=8, framealpha=0.7)
    ax4.grid(True, alpha=0.25)
    ax4.set_xlim(x_min, x_max)

    # x 轴格式
    ax4.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax4.xaxis.set_major_locator(mdates.YearLocator())
    plt.setp(ax4.xaxis.get_majorticklabels(), rotation=0, ha="center", fontsize=9)

    # ---- 嵌入绩效指标表格 ----
    metrics_text = (
        f"累计收益: {metrics.get('累计收益','-')}  |  "
        f"年化收益: {metrics.get('年化收益率','-')}  |  "
        f"年化波动: {metrics.get('年化波动率','-')}  |  "
        f"夏普: {metrics.get('夏普比率','-')}\n"
        f"最大回撤: {metrics.get('最大回撤','-')}  |  "
        f"胜率: {metrics.get('胜率(日)','-')}  |  "
        f"年均换手: {metrics.get('年均换手率','-')}  |  "
        f"再平衡次数: {metrics.get('再平衡次数','-')}"
    )
    fig.text(0.06, 0.005, metrics_text, fontsize=9,
             bbox=dict(boxstyle="round,pad=0.4", facecolor="#F8F9FA",
                       edgecolor="#BDC3C7", alpha=0.9),
             verticalalignment="bottom")

    # ---- 保存 ----
    if save_path is None:
        save_path = str(_get_strategy_dir() / "inverse_volatility.png")
    plt.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"[图片已保存] {save_path}")


def run_backtest(lookback=60, rebalance_freq="M", start_date=None):
    """一键回测"""
    from dataStorage.data_reader import DataReader

    print("=" * 55)
    print("  波动率倒数资产配置策略回测")
    print(f"  波动率窗口: {lookback}日  |  再平衡频率: {rebalance_freq}")
    print("=" * 55)

    print("\n[1] 加载资产数据...")
    with DataReader() as reader:
        df = load_asset_data(reader, ALL_ASSETS)

        print("\n[1.5] 加载汇率数据并调整境外资产收益率(→人民币计价)...")
        fx_df = load_fx_data(reader)

    if fx_df is not None:
        df = apply_fx_adjustment(df, fx_df)

    if start_date is not None:
        df = df[df["trade_date"] >= start_date].copy()
        print(f"  回测起始日期: {start_date}")
    print(f"  总计 {len(df)} 条日线数据")

    print(f"\n[2] 计算波动率倒数权重...")
    weights_df = compute_inverse_vol_weights(df, lookback=lookback, rebalance_freq=rebalance_freq)

    print(f"\n[3] 计算组合收益 & 每日仓位...")
    port_df, daily_w, turnover_df, trade_detail_df = compute_portfolio_returns(df, weights_df)

    print(f"\n[4] 绩效评估:")
    metrics = compute_metrics(port_df, turnover_df, rebalance_freq=rebalance_freq)
    print("-" * 50)
    for k, v in metrics.items():
        print(f"  {k}: {v}")
    print("-" * 50)

    return port_df, weights_df, daily_w, turnover_df, trade_detail_df, metrics


# ============================================================
# 主入口
# ============================================================
if __name__ == "__main__":
    LOOKBACK = 60
    REBALANCE = "W"
    START_DATE = "20150101"

    port_df, weights_df, daily_w, turnover_df, trade_detail_df, metrics = run_backtest(
        lookback=LOOKBACK,
        rebalance_freq=REBALANCE,
        start_date=START_DATE,
    )

    save_dir = _get_strategy_dir()
    print(f"\n[导出] 策略结果目录: {save_dir}")

    # ---- Excel 1: 回测结果（净值 + 仓位 + 操作）----
    port_df["date"] = pd.to_datetime(port_df["trade_date"], format="%Y%m%d")
    port_nav = (1 + port_df["portfolio_ret"].fillna(0)).cumprod()
    port_nav /= port_nav.iloc[0]
    bench_nav = (1 + port_df["benchmark_ret"].fillna(0)).cumprod()
    bench_nav /= bench_nav.iloc[0]
    excess_nav = port_nav / bench_nav
    port_dd = (port_nav.cummax() - port_nav) / port_nav.cummax()
    bench_dd_series = (bench_nav.cummax() - bench_nav) / bench_nav.cummax()

    nav_df = pd.DataFrame({
        "交易日期": port_df["trade_date"],
        "策略日收益": port_df["portfolio_ret"],
        "基准日收益": port_df["benchmark_ret"],
        "策略净值": port_nav.values,
        "基准净值": bench_nav.values,
        "超额净值": excess_nav.values,
        "策略回撤": port_dd.values,
        "基准回撤": bench_dd_series.values,
    })

    # ---- Excel 2: 每日仓位 ----
    position_out = daily_w.pivot_table(
        index="trade_date", columns="name", values="weight"
    ).reset_index()
    position_out.rename(columns={"trade_date": "交易日期"}, inplace=True)

    # ---- Excel 3: 操作记录（换手率 + 买卖明细）----
    if turnover_df is not None and len(turnover_df) > 0:
        trade_out = turnover_df.rename(columns={
            "trade_date": "交易日期",
            "turnover": "换手率",
        })
    else:
        trade_out = pd.DataFrame()

    if trade_detail_df is not None and len(trade_detail_df) > 0:
        detail_out = trade_detail_df.rename(columns={
            "trade_date": "交易日期",
            "ts_code": "指数代码",
            "name": "指数名称",
            "prev_weight": "调整前权重",
            "new_weight": "调整后权重",
            "weight_change": "权重变化",
            "direction": "操作方向",
        })
    else:
        detail_out = pd.DataFrame()

    # ---- 写入 Excel ----
    excel_path = str(save_dir / "inverse_volatility.xlsx")
    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        nav_df.to_excel(writer, sheet_name="净值与收益", index=False)
        position_out.to_excel(writer, sheet_name="每日仓位", index=False)
        if not trade_out.empty:
            trade_out.to_excel(writer, sheet_name="操作记录", index=False)
        if not detail_out.empty:
            detail_out.to_excel(writer, sheet_name="买卖明细", index=False)
        pd.DataFrame([metrics]).to_excel(writer, sheet_name="绩效指标", index=False)
    print(f"[Excel已保存] {excel_path}")

    # ---- 作图 ----
    plot_result(port_df, weights_df, daily_w, turnover_df, metrics,
                save_path=str(save_dir / "inverse_volatility.png"))

    print("\n回测完成!")

"""
测试 X2Strategy: Team Agent 模式和 Workflow HITL 模式
====================================================

提供三种测试入口:
  - test_team():             测试 team.py 的 run_x2strategy (Team Agent 编排)
  - test_workflow():         测试 strategy_wf.py 的 run_strategy_workflow (8步 HITL 工作流)
  - test_workflow_simple():  测试 strategy_wf.py 的 run_strategy_workflow_simple (3步精简版)

用法:
    # 直接运行本脚本，交互输入路径并选择测试模式
    python test/x2strategy.py

    # 在 PyCharm console 中
    from test.x2strategy import test_team, test_workflow, test_workflow_simple, run
    test_team("D:/path/to/paper.pdf")
    test_workflow("D:/path/to/paper.pdf")
    test_workflow_simple("D:/path/to/paper.pdf", data_files=["data.csv"])
    run()  # 交互选择
"""
import sys
import os
from pathlib import Path

# 将项目根目录加入 sys.path，确保 src 模块可导入
# 兼容脚本运行和 PyCharm console 中直接执行
try:
    project_root = str(Path(__file__).resolve().parent.parent)
except NameError:
    # console 中没有 __file__，用当前工作目录或硬编码路径
    project_root = os.getcwd()
sys.path.insert(0, project_root)


def test_team(pdf_path: str):
    """
    测试 Team Agent 模式: run_x2strategy
    由 Team 编排 Paper2Spec + Spec2Code 两个子 Agent，自动完成全流程。

    参数:
        pdf_path: PDF论文路径
    """
    from src.llm.agent.team import run_x2strategy
    print("=" * 70)
    print("  X2Strategy — Team Agent 模式测试")
    print("=" * 70)
    print(f"  输入文件: {pdf_path}")
    print()

    result = run_x2strategy(pdf_path)
    print("\n最终结果:", result)
    return result


def test_workflow(pdf_path: str):
    """
    测试 Workflow HITL 模式: run_strategy_workflow
    将 x2strategy 管线拆分为 8 步，每步暂停等待用户确认 (a/r/e)。

    参数:
        pdf_path: PDF论文路径

    注意: 在 PyCharm console 中调用时，HITL 交互的 input() 可能受限，
    建议通过 python test/x2strategy.py 方式运行。
    """
    from src.llm.agent.strategy_wf import run_strategy_workflow
    print("=" * 70)
    print("  X2Strategy — Workflow HITL 模式测试 (8步)")
    print("=" * 70)
    print(f"  输入文件: {pdf_path}")
    print("  8 步流程: 输入确认 → PDF解析 → 策略提取 → 策略审查")
    print("            → 代码生成 → 代码验证 → 回测执行 → 诊断报告")
    print("  每步暂停等待: a(确认) / r(修改) / e(编辑)")
    print()

    result = run_strategy_workflow(pdf_path)
    return result


def test_workflow_simple(pdf_path: str, data_files: list[str] = None):
    """
    测试 Workflow Simple HITL 模式: run_strategy_workflow_simple
    将 x2strategy 管线合并为 3 步，每步暂停等待用户确认 (a/r/e)。

    步骤:
      1. Paper2Spec 全流程 — 解析 + 提取 + 审查（原1-4步合并）
      2. 代码生成与验证  — 生成 + AST/结构检查（原5-6步合并）
      3. 回测与诊断      — 回测 + 对比论文预期（原7-8步合并）

    参数:
        pdf_path:   PDF论文路径
        data_files: 可选的数据文件列表，复制到输入目录供回测使用
                    例如: ["data.csv", "factors.xlsx"]

    注意: 在 PyCharm console 中调用时，HITL 交互的 input() 可能受限，
    建议通过 python test/x2strategy.py 方式运行。
    """
    from src.llm.agent.strategy_wf import run_strategy_workflow_simple
    print("=" * 70)
    print("  X2Strategy — Workflow Simple HITL 模式测试 (3步)")
    print("=" * 70)
    print(f"  输入文件: {pdf_path}")
    if data_files:
        print(f"  数据文件: {len(data_files)} 个 — {data_files}")
    print("  3 步流程: Paper2Spec全流程 → 代码生成与验证 → 回测与诊断")
    print("  每步暂停等待: a(确认) / r(修改) / e(编辑)")
    print()

    result = run_strategy_workflow_simple(pdf_path, data_files=data_files)
    return result


def run():
    """交互选择测试模式。"""
    print("=" * 70)
    print("  X2Strategy 测试运行器")
    print("=" * 70)
    print()

    pdf_path = input("请输入PDF论文路径: ").strip()
    if not pdf_path:
        print("未输入路径，退出。")
        return

    print()
    print("  1. Team Agent 模式     — 自动运行全流程 (Team 编排)")
    print("  2. Workflow 8步 HITL   — 8步工作流，每步人工确认")
    print("  3. Workflow 3步 Simple  — 精简版3步工作流，每步人工确认")
    print("  q. 退出")
    print()

    choice = input("请选择 [1/2/3/q]: ").strip().lower()
    if choice in {"1", "team"}:
        test_team(pdf_path)
    elif choice in {"2", "workflow", "wf"}:
        test_workflow(pdf_path)
    elif choice in {"3", "simple", "wf3"}:
        data = input("数据文件路径（多个用逗号分隔，无则回车）: ").strip()
        data_files = [f.strip() for f in data.split(",") if f.strip()] if data else None
        test_workflow_simple(pdf_path, data_files=data_files)
    elif choice in {"q", "quit", "exit"}:
        print("已退出。")
    else:
        print(f"无效选项: {choice}")


if __name__ == "__main__":
    test_workflow_simple(
        r"D:/code/invest/data/基于阻力支撑相对强度（RSRS）的市场择时.pdf",
        [r"D:/code/invest/data/指数日行情.csv"])

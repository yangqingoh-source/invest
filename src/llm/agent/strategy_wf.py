"""
X2Strategy Workflow with Human-in-the-Loop
===========================================
将 x2strategy 管线拆分为 8 个步骤，每一步都有 Human-in-the-Loop 确认机制。

流程:
  输入确认 → PDF解析 → 策略提取 → 策略审查 → 代码生成 → 代码验证 → 回测执行 → 诊断报告

基于 agno workflow 框架，每一步支持:
  - a 确认继续
  - r 输入修改意见并重跑本步骤
  - e 直接编辑输出后继续

用法:
    from agent.strategy_wf import run_strategy_workflow
    run_strategy_workflow("path/to/paper.pdf")

或直接运行:
    python src/llm/agent/strategy_wf.py
"""

import os
import sys
import re
import json
import shutil
import yaml
import logging
from pathlib import Path

# ── 配置文件路径 ───────────────────────────────────────────────
_CONFIG_PATH = "D:/code/invest/src/config/sysConfig.yaml"

# ── 兼容脚本运行和 PyCharm console（console 中无 __file__）─────
try:
    _STRATEGY_WF_DIR = Path(__file__).resolve().parent
except NameError:
    _STRATEGY_WF_DIR = Path(os.getcwd()) / "src" / "llm" / "agent"

# ── 确保 x2strategy 模块可导入 ────────────────────────────────
_X2STRATEGY_DIR = _STRATEGY_WF_DIR.parent / "skills" / "x2strategy"
if str(_X2STRATEGY_DIR) not in sys.path:
    sys.path.insert(0, str(_X2STRATEGY_DIR))


# ── 加载配置（路径解析） ────────────────────────────────────────
def _load_config() -> dict:
    """加载 sysConfig.yaml，将相对路径转为绝对路径。"""
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    base_dir = cfg.get("base_dir", "")
    for key in ("input_dir", "output_dir"):
        path = cfg["x2strategy"].get(key, "")
        if path and base_dir and not os.path.isabs(path):
            cfg["x2strategy"][key] = os.path.join(base_dir, path)
    return cfg


_CFG = _load_config()

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.workflow import OnReject
from agno.workflow.step import Step
from agno.workflow.types import HumanReview, StepInput, StepOutput
from agno.workflow.workflow import Workflow

from src.llm.model.common_llm import llm

from .tools.paper_tools import (
    parse_pdf_to_content,
    extract_specs_from_content,
    content_to_text,
    spec_to_text,
)
from .tools.backtest_tools import (
    validate_strategy_code,
    save_code_to_file,
    run_backtest,
)

logger = logging.getLogger(__name__)

# ── 数据库 & 工作空间 ──────────────────────────────────────────
DB_FILE: Path = Path("tmp/x2strategy_wf_hitl.db")
WORKSPACE_PATH: Path = _STRATEGY_WF_DIR

# ── 输出根目录（从 sysConfig.yaml 读取） ────────────────────────
_OUTPUT_ROOT = _CFG["x2strategy"]["output_dir"]
_INPUT_ROOT = _CFG["x2strategy"]["input_dir"]

# 确保目录存在
os.makedirs(_OUTPUT_ROOT, exist_ok=True)
os.makedirs(_INPUT_ROOT, exist_ok=True)

# 设置环境变量供 paper2spec 子模块使用
os.environ.setdefault("PAPER2SPEC_LIBRARY_PATH", _OUTPUT_ROOT)
os.environ.setdefault("PAPER2SPEC_MODEL", "deepseek/deepseek-chat")

# ═══════════════════════════════════════════════════════════════
# HumanReview 配置
# ═══════════════════════════════════════════════════════════════

def review_config(step_name: str, max_retries: int = 3) -> HumanReview:
    """为每个步骤创建统一的 HITL 确认配置。"""
    return HumanReview(
        requires_output_review=True,
        output_review_message=(
            f"请确认【{step_name}】的输出。\n"
            "输入 a 确认继续；\n"
            "输入 r 填写修改意见并重跑本步骤；\n"
            "输入 e 直接编辑输出后继续。"
        ),
        on_reject=OnReject.retry,
        max_retries=max_retries,
    )


# ═══════════════════════════════════════════════════════════════
# Step 1: 输入确认与准备 (executor)
# ═══════════════════════════════════════════════════════════════

def _slugify(text: str) -> str:
    """标题转文件系统安全名称。"""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[-\s]+", "_", text)
    return text[:80].rstrip("_") or "paper"


def step_input_preparation(step_input: StepInput) -> StepOutput:
    """
    确认输入文件、用户指令，准备输出目录和文件归档。

    输入: 论文路径 或 spec.json 路径（从 workflow_message 或上一步获取）
    输出: 结构化的路径信息和上下文
    """
    user_input = step_input.input or getattr(step_input, "workflow_message", "") or ""

    # 尝试从输入中提取文件路径
    input_path = user_input.strip()

    if not input_path or not os.path.isfile(input_path):
        return StepOutput(
            step_name="1. 输入确认与准备",
            content=json.dumps({
                "error": f"输入文件不存在或未指定: {input_path}",
                "input_path": input_path,
                "status": "failed",
            }, ensure_ascii=False, indent=2),
            success=False,
        )

    # 确定 paper_slug
    basename = os.path.splitext(os.path.basename(input_path))[0]
    slug = _slugify(basename)

    # 创建输出目录
    input_dir = os.path.dirname(input_path)
    paper_output_dir = os.path.join(_OUTPUT_ROOT, slug)
    os.makedirs(paper_output_dir, exist_ok=True)

    # 复制原始文件到输出目录（如果不在同一位置）
    dest = os.path.join(paper_output_dir, os.path.basename(input_path))
    if os.path.abspath(input_path) != os.path.abspath(dest):
        shutil.copy2(input_path, dest)

    ext = os.path.splitext(input_path)[1].lower()
    input_type = {
        ".pdf": "PDF论文",
        ".md": "Markdown策略草稿",
        ".docx": "DOCX研报",
        ".txt": "纯文本",
        ".json": "策略规格JSON",
    }.get(ext, f"未知类型 ({ext})")

    result = {
        "input_path": os.path.abspath(input_path),
        "input_type": input_type,
        "extension": ext,
        "paper_slug": slug,
        "output_dir": paper_output_dir,
        "source_file": os.path.basename(input_path),
        "status": "ready",
        "hint": "",
    }

    # 如果已经是 spec.json，提示可以跳过解析步骤
    if input_path.endswith(".json"):
        result["hint"] = "输入是JSON文件，可以直接跳转到策略审查或代码生成步骤。"

    logger.info("Step 1 完成: slug=%s, output_dir=%s", slug, paper_output_dir)
    return StepOutput(
        step_name="1. 输入确认与准备",
        content=json.dumps(result, ensure_ascii=False, indent=2),
        success=True,
    )


# ═══════════════════════════════════════════════════════════════
# Step 2: PDF 解析 (Agent)
# ═══════════════════════════════════════════════════════════════

PAPER_PARSE_PROMPT = """你是量化金融论文解析专家。请使用 parse_pdf_to_content 工具解析论文。

## 任务
1. 调用 parse_pdf_to_content 解析指定的 PDF/MD/DOCX 文件
2. 调用 content_to_text 将结果转为可读 Markdown 展示给用户
3. 将解析结果保存为 {output_dir}/content.json 和 {output_dir}/content.md

## 输出要求
- 展示论文标题、摘要、方法论概要
- 说明文档篇幅（字符数）和解析模式
- 清楚列出提取到的三个核心部分：方法论、数据描述、信号逻辑

## 注意
- 如果解析失败，请说明具体错误原因
- 不要编造论文中没有的内容
- 完成后输出"解析完成"，然后等待用户确认"""

paper_parse_agent = Agent(
    name="PDF解析Agent",
    model=llm,
    tools=[parse_pdf_to_content, content_to_text],
    description="将PDF论文解析为结构化 PaperContent",
    instructions=PAPER_PARSE_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# Step 3: 策略提取 (Agent)
# ═══════════════════════════════════════════════════════════════

SPEC_EXTRACT_PROMPT = """你是量化策略提取专家。请使用 extract_specs_from_content 工具从论文内容中提取策略规格。

## 任务
1. 从上一步解析的 PaperContent 中提取策略规格
2. 调用 spec_to_text 将结果转为可读 Markdown 展示给用户
3. 将提取结果保存为 {output_dir}/spec.json 和 {output_dir}/spec.md

## 输出要求
- 清楚说明检测到几个独立策略
- 对每个策略列出：名称、类型、指标数量、逻辑步骤数、执行计划数
- 如果有多个策略，帮助用户理解它们的区别

## 注意
- 如果提取结果中有 needs_human_review 标记，请在输出中特别标注
- 这些标记将在下一步"策略审查"中处理"""

spec_extract_agent = Agent(
    name="策略提取Agent",
    model=llm,
    tools=[extract_specs_from_content, spec_to_text],
    description="从 PaperContent 提取策略规格 StrategySpec",
    instructions=SPEC_EXTRACT_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# Step 4: 策略审查与修复 (Agent)
# ═══════════════════════════════════════════════════════════════

SPEC_REVIEW_PROMPT = """你是量化策略审查专家。请仔细审查上一步提取的策略规格，确保其质量满足代码生成要求。

## 审查清单

### 1. extraction_quality.md 质量规则检查
请阅读并对照 {x2strategy_dir}/references/extraction_quality.md 中的规则，逐项检查:
- 推导的公式/常量是否有论文原文支撑？（无支撑则标记 needs_human_review）
- allocation/portfolio_weights 策略是否保留了原始权重（未自行归一化）？
- lookback_period 是否来自论文原文，而非猜测的默认值？
- data_semantics 和 executable_explanation 字段是否完备？

### 2. needs_human_review 处理
- 列出所有 needs_human_review 项
- 对每一项给出具体的待确认问题
- 优先请用户提供补充信息，而非自行编造

### 3. Operator Pitfall 检查
- 确认是否需要运行 operator_pitfalls.py 做语义检索
- 如需要，告知用户运行命令，然后将匹配到的坑点作为审计清单检查

### 4. 多策略选择
- 如果检测到多个策略，请展示它们以便用户选择目标策略
- 参数变体不是独立策略，但不同的执行计划(长仓/多空)可以并存

## 输出要求
- 审查结论：通过 / 需修复
- 问题清单，区分 ERROR（必须修复）和 WARNING（建议修复）
- needs_human_review 项的具体问题
- 目标策略/执行计划的选择建议

## 注意
- 不要从记忆中重构公式，必须依据论文原文
- 证据优先级: 论文原文 > 用户指令 > 已提取内容 > Pitfall索引"""

spec_review_agent = Agent(
    name="策略审查Agent",
    model=llm,
    tools=[],
    description="审查提取出的策略规格质量，标记需要人工确认的歧义点",
    instructions=SPEC_REVIEW_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# Step 5: 代码生成 (Agent)
# ═══════════════════════════════════════════════════════════════

_CODE_GEN_PROMPT_TEMPLATE = """你是 Backtrader 量化策略代码生成专家。根据审查通过的策略规格生成可执行代码。

## 输入
- 审查通过的策略规格 (spec.json)
- 用户自定义的指令和约束（instruction_context）

## 代码生成规范

### 读取参考文档
开始前请先读取以下参考文档:
- {x2strategy_dir}/references/spec2code.md — 代码生成主规范
- {x2strategy_dir}/references/backtrader_patterns.md — Backtrader 模式参考
- {x2strategy_dir}/references/indicator_cookbook.md — 指标实现 cookbook
- {x2strategy_dir}/references/data_sources.md — 数据源使用说明

### 代码结构（基于 {x2strategy_dir}/assets/backtrader_template.py 模板）
生成单个独立的 Python 文件，包含:
1. 导入: backtrader, yfinance, datetime, json, matplotlib(Agg 模式)
2. 数据加载: 优先使用 tushare 本地 SQLite 数据库 (data_reader.read_table)
3. Strategy 类: 在 __init__() 中定义指标，在 next() 中实现交易逻辑
4. Cerebro 设置: Broker 配置、分析器、初始资金 100000
5. 指标输出: 打印 Sharpe、最大回撤、总收益、最终组合价值等为 JSON
6. 可视化: 权益曲线、回撤图保存到 results/
7. if __name__ == "__main__" 入口守卫

### 映射规则
| Spec 概念 | Backtrader 实现 |
|-----------|----------------|
| 技术指标 (Indicator) | bt.indicators.SMA/RSI/MACD/... 在 __init__() 中 |
| 自定义/复合指标 | bt.Indicator 子类或 next() 内联计算 |
| 横截面指标 | next() 中跨数据源计算 |
| 逻辑管线 (LogicStep) | next() 中的条件判断序列 |
| 执行计划 (ExecutionPlan) | self.buy() / self.sell() / order_target_percent() |
| 仓位管理 (PositionSizing) | self.broker.getvalue() 计算 |

### 输出路径
代码保存到: {output_dir}/strategy_{{name}}.py

### 重要
- 仅实现审查通过的目标策略，跳过 theoretical_only/evaluation_only 指标
- allocation 类型策略：不要自行归一化权重
- 使用向量化的 pandas/numpy 操作，避免逐元素循环
- 完成后调用 save_code_to_file 保存代码

### Windows GBK 兼容约束（必须严格遵守）
以下约束用于确保代码在 Windows 中文环境下通过 subprocess 调用时不会出现编码错误：
1. **print 输出禁止使用 emoji 和特殊 Unicode 字符**（如 📊📈¥⚠️✅❌📂🚀📄💾）
   - 用纯 ASCII 或英文替代，例如用 "[OK]" 替代 "✅"，用 "[WARN]" 替代 "⚠️"
2. **CSV 数据加载时，日期列必须显式按格式解析**：
   - 如果 trade_date 是整数（如 20050104），必须用 `pd.to_datetime(col.astype(str), format='%Y%m%d')` 解析
   - 如果 trade_date 是字符串，必须用 `pd.to_datetime(col)` 解析
   - 不要依赖 `index_col=0` 或 `parse_dates=True` 的默认行为，应显式指定列名和格式
3. **OLS 回归等数学计算优先使用 `numpy.linalg.lstsq`**，不要用 `bt.indicators.SumN` 拼近似公式"""

code_gen_agent = Agent(
    name="代码生成Agent",
    model=llm,
    tools=[save_code_to_file],
    description="将策略规格生成为可执行的 Backtrader 代码",
    instructions=_CODE_GEN_PROMPT_TEMPLATE,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# Step 6: 代码验证 (executor)
# ═══════════════════════════════════════════════════════════════

def step_code_validation(step_input: StepInput) -> StepOutput:
    """
    使用 validate_strategy_code 验证上一步生成的代码。

    AST 语法检查 + Backtrader 结构检查 + 指标存在性检查。
    三级检查: Level 1 语法错误(硬) → Level 2 结构警告 → Level 3 指标存在性(硬)
    """
    # 从上一步获取代码内容
    prev_content = step_input.get_step_content("5. 代码生成") or ""
    # 从工作流中获取 output_dir
    prep_raw = step_input.get_step_content("1. 输入确认与准备") or "{}"
    try:
        prep_data = json.loads(prep_raw)
    except json.JSONDecodeError:
        prep_data = {}
    output_dir = prep_data.get("output_dir", _OUTPUT_ROOT)

    # 查找生成的策略文件
    strategy_files = []
    if os.path.isdir(output_dir):
        strategy_files = sorted(
            Path(output_dir).glob("strategy_*.py"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

    if not strategy_files:
        # 尝试从 save_code_to_file 的结果中提取路径
        return StepOutput(
            step_name="6. 代码验证",
            content=json.dumps({
                "error": "未找到生成的策略文件",
                "output_dir": output_dir,
                "status": "failed",
                "hint": "请确保上一步已成功生成并保存策略代码文件",
            }, ensure_ascii=False, indent=2),
            success=False,
        )

    validation_results = []
    all_valid = True

    for sf in strategy_files:
        try:
            code = sf.read_text(encoding="utf-8")
        except Exception as e:
            validation_results.append({
                "file": str(sf),
                "valid": False,
                "error": f"读取文件失败: {e}",
            })
            all_valid = False
            continue

        result_str = validate_strategy_code(code)
        try:
            result = json.loads(result_str)
        except json.JSONDecodeError:
            result = {"valid": False, "errors": [result_str], "warnings": []}

        result["file"] = str(sf)
        result["file_size"] = len(code)
        validation_results.append(result)
        if not result.get("valid"):
            all_valid = False

    content = json.dumps({
        "status": "passed" if all_valid else "failed",
        "total_files": len(strategy_files),
        "results": validation_results,
        "summary": "所有文件验证通过" if all_valid else "存在验证失败的文件，请查看详情",
    }, ensure_ascii=False, indent=2)

    logger.info("Step 6 完成: valid=%s, files=%d", all_valid, len(strategy_files))
    return StepOutput(
        step_name="6. 代码验证",
        content=content,
        success=all_valid,
    )


# ═══════════════════════════════════════════════════════════════
# Step 7: 回测执行 (executor)
# ═══════════════════════════════════════════════════════════════

def step_run_backtest(step_input: StepInput) -> StepOutput:
    """
    执行策略回测，收集性能指标。

    对上一步验证通过的每个策略文件，依次执行回测。
    子进程执行，超时控制（默认 300 秒）。
    """
    prep_raw = step_input.get_step_content("1. 输入确认与准备") or "{}"
    try:
        prep_data = json.loads(prep_raw)
    except json.JSONDecodeError:
        prep_data = {}
    output_dir = prep_data.get("output_dir", _OUTPUT_ROOT)

    validation_raw = step_input.get_step_content("6. 代码验证") or "{}"
    try:
        validation_data = json.loads(validation_raw)
    except json.JSONDecodeError:
        validation_data = {}

    validation_results = validation_data.get("results", [])

    # 只回测验证通过的文件
    valid_files = [
        r.get("file") for r in validation_results
        if r.get("valid") and r.get("file")
    ]

    if not valid_files:
        return StepOutput(
            step_name="7. 回测执行",
            content=json.dumps({
                "error": "没有验证通过的文件可供回测",
                "status": "failed",
            }, ensure_ascii=False, indent=2),
            success=False,
        )

    backtest_results = []
    all_success = True

    for sf_path in valid_files:
        logger.info("执行回测: %s", sf_path)
        result_str = run_backtest(sf_path)
        try:
            result = json.loads(result_str)
        except json.JSONDecodeError:
            result = {"status": "error", "error": result_str}

        result["file"] = sf_path
        backtest_results.append(result)

        if result.get("status") != "success":
            all_success = False

    # 尝试从 stdout 中提取指标
    metrics_summary = []
    for br in backtest_results:
        stdout = br.get("stdout", "")
        metrics = {}
        try:
            # 尝试解析 stdout 中的 JSON 指标
            lines = stdout.strip().split("\n")
            for line in reversed(lines):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        metrics = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
        except Exception:
            pass
        if metrics:
            metrics_summary.append({
                "file": br.get("file"),
                "metrics": metrics,
            })

    content = json.dumps({
        "status": "completed" if all_success else "partial_failure",
        "total_files": len(valid_files),
        "results": backtest_results,
        "metrics_summary": metrics_summary,
        "summary": "所有回测执行完毕" if all_success else "部分回测失败，请查看详情",
    }, ensure_ascii=False, indent=2)

    logger.info("Step 7 完成: success=%s, files=%d", all_success, len(valid_files))
    return StepOutput(
        step_name="7. 回测执行",
        content=content,
        success=all_success,
    )


# ═══════════════════════════════════════════════════════════════
# Step 8: 诊断报告 (Agent)
# ═══════════════════════════════════════════════════════════════

DIAGNOSIS_PROMPT = """你是量化策略诊断专家。对比回测结果与论文预期，生成诊断报告。

## 任务
1. 提取 spec.json 中的 expected_performance（论文报告的性能指标）
2. 从上一步回测结果的 metrics_summary 中提取实际指标
3. 逐项对比，判断匹配程度

## 对比维度
- Sharpe ratio: 论文预期 vs 回测实际
- 年化收益率 (annual_return)
- 最大回撤 (max_drawdown)
- 总收益率 (total_return)
- 最终组合价值 (final_value / return_value)

## 匹配判定
- match: 各项偏差在合理范围内（同一数量级）
- partial: 部分指标匹配，部分偏离
- mismatch: 关键指标严重偏离
- no_expectation: 论文未报告可比指标

## 输出内容
- 策略名称
- 匹配状态 (match_status)
- 预期 vs 实际指标对比表
- 偏差分析 (deviations)
- 改进建议 (recommendations)
- 总结性摘要 (summary)

## 注意
- 回测结果可能因为数据源差异、交易成本、实现差异而与论文结果有偏差
- 合理地分析偏差的可能原因
- 不要为了"匹配"而选择性地忽略偏差"""

diagnosis_agent = Agent(
    name="诊断报告Agent",
    model=llm,
    tools=[],
    description="对比回测结果与论文预期，生成诊断报告",
    instructions=DIAGNOSIS_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# 构建 Workflow
# ═══════════════════════════════════════════════════════════════

strategy_workflow = Workflow(
    name="X2Strategy-策略管线-HITL",
    db=SqliteDb(db_file=str(DB_FILE)),
    steps=[
        Step(
            name="1. 输入确认与准备",
            executor=step_input_preparation,
            description="验证输入文件、创建输出目录、复制源文件归档",
            human_review=review_config("1. 输入确认与准备"),
        ),
        Step(
            name="2. PDF解析",
            agent=paper_parse_agent,
            description="将PDF/MD/DOCX论文解析为结构化 PaperContent",
            human_review=review_config("2. PDF解析"),
        ),
        Step(
            name="3. 策略提取",
            agent=spec_extract_agent,
            description="从 PaperContent 中提取策略规格 StrategySpec（5层LLM提取）",
            human_review=review_config("3. 策略提取"),
        ),
        Step(
            name="4. 策略审查与修复",
            agent=spec_review_agent,
            description="审查提取质量、运行 Operator Pitfall 检查、处理 needs_human_review",
            human_review=review_config("4. 策略审查与修复"),
        ),
        Step(
            name="5. 代码生成",
            agent=code_gen_agent,
            description="根据审查通过的策略规格生成可执行 Backtrader 代码",
            human_review=review_config("5. 代码生成"),
        ),
        Step(
            name="6. 代码验证",
            executor=step_code_validation,
            description="AST语法检查 + Backtrader结构检查 + 指标存在性检查",
            human_review=review_config("6. 代码验证"),
        ),
        Step(
            name="7. 回测执行",
            executor=step_run_backtest,
            description="子进程执行策略代码，收集性能指标",
            human_review=review_config("7. 回测执行"),
        ),
        Step(
            name="8. 诊断报告",
            agent=diagnosis_agent,
            description="对比回测结果与论文预期，生成偏差分析和改进建议",
            human_review=review_config("8. 诊断报告"),
        ),
    ],
)


# ═══════════════════════════════════════════════════════════════
# CLI 交互循环
# ═══════════════════════════════════════════════════════════════

def read_multiline(prompt: str) -> str:
    """读取多行输入，单独一行 . 结束。"""
    print(prompt)
    print("输入单独一行 . 结束。")
    lines: list[str] = []
    while True:
        line = input()
        if line.strip() == ".":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def review_paused_steps(workflow: Workflow, run_output):
    """
    处理 Workflow 暂停状态，让用户逐步骤确认输出。

    支持三种操作:
      a/approve  — 确认继续
      r/reject   — 输入修改意见并重跑本步骤
      e/edit     — 直接编辑输出后继续
    """
    while run_output.is_paused:
        output_reviews = getattr(run_output, "steps_requiring_output_review", None) or []
        if not output_reviews:
            raise RuntimeError("Workflow 暂停，但未找到 output-review 需求。")

        for req in output_reviews:
            print("\n" + "=" * 70)
            step_name = getattr(req, "step_name", "")
            retry_count = getattr(req, "retry_count", 0)
            output_review_message = getattr(req, "output_review_message", "")
            step_output = getattr(req, "step_output", None)
            step_content = getattr(step_output, "content", "")

            print(f"  待确认步骤: {step_name}")
            if retry_count > 0:
                print(f"  重试次数: {retry_count}")
            if output_review_message:
                print(f"  {output_review_message}")
            print("-" * 70)
            # 截断过长内容以便显示
            display_content = step_content if len(str(step_content)) <= 3000 else str(step_content)[:3000] + "\n...(内容过长,已截断)"
            print(display_content)
            print("-" * 70)

            while True:
                choice = input("[a]确认继续 / [r]输入修改意见并重跑 / [e]直接编辑输出: ").strip().lower()
                if choice in {"a", "approve", "y", "yes"}:
                    req.confirm()
                    print("已确认...")
                    break
                if choice in {"r", "reject", "n", "no"}:
                    feedback = read_multiline("请输入修改意见，系统会带着反馈重新执行当前步骤：")
                    if feedback:
                        req.reject(feedback=feedback)
                    else:
                        req.reject()
                    print("已拒绝，理由：", feedback)
                    break
                if choice in {"e", "edit"}:
                    edited = read_multiline("请输入修正后的完整输出，系统会用它替换当前步骤输出并继续：")
                    req.edit(edited)
                    print("已修改, 修改建议：", edited)
                    break
                print("请输入 a、r 或 e。")

        run_output = workflow.continue_run(run_output)

    return run_output


def run_strategy_workflow(input_path: str) -> str:
    """
    运行完整的 x2strategy 工作流。

    参数:
        input_path: 输入文件路径（PDF/MD/DOCX/TXT/JSON）

    返回:
        工作流最终输出内容
    """
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    logger.info("========== X2Strategy Workflow 启动 ==========")
    logger.info("输入文件: %s", input_path)

    print("\n" + "=" * 70)
    print(f"  X2Strategy 策略管线工作流 (Human-in-the-Loop)")
    print(f"  输入: {input_path}")
    print("=" * 70)
    print()

    # 启动工作流
    run_output = strategy_workflow.run(input_path)

    # 进入 HITL 交互循环
    run_output = review_paused_steps(strategy_workflow, run_output)

    print("\n" + "=" * 70)
    print("  Workflow 完成!")
    print("=" * 70)
    print(run_output.content)
    logger.info("========== X2Strategy Workflow 完成 ==========")

    return run_output.content


# ═══════════════════════════════════════════════════════════════
# strategy_workflow_simple — 3步精简版
# =========================================
# 合并 1-4 (paper2spec 全流程) → 合并 5-6 (代码生成+验证) → 合并 7-8 (回测+诊断)
# ═══════════════════════════════════════════════════════════════

_DB_FILE_SIMPLE: Path = Path("tmp/x2strategy_wf_simple_hitl.db")

# ── Step A: paper2spec 全流程 Agent ────────────────────────────

PAPER2SPEC_FULL_PROMPT = """你是量化金融论文解析与策略提取专家。请一次性完成论文解析和策略提取的全流程。

## 工具
你可以使用以下工具（已按依赖顺序排列）：
- **parse_pdf_to_content**: 解析PDF/MD/DOCX论文，提取结构化 PaperContent（方法论、数据描述、信号逻辑）
- **content_to_text**: 将 PaperContent JSON 转为可读 Markdown
- **extract_specs_from_content**: 从 PaperContent 中提取策略规格 StrategySpec（5层LLM提取：检测→元数据→指标→逻辑管线→执行计划）
- **spec_to_text**: 将 ExtractionResult JSON 转为可读 Markdown

## 工作流程
1. 解析输入文件 → 得到 PaperContent（title, abstract, methodology, data_description, signal_logic）
2. 提取策略规格 → 得到 StrategySpec[]（每个策略含 indicators, logic_pipeline, execution_plan, risk_management）
3. 审查提取质量：
   - 检查公式/常量是否有论文原文支撑（未支撑则标记 needs_human_review）
   - 检查 allocation/portfolio_weights 策略是否保留了原始权重（未自行归一化）
   - 检查 lookback_period 是否来自原文，而非猜测默认值
   - 如有多策略，帮助用户理解区别并选择目标策略
4. 输出到 {output_dir}/ 目录:
   - content.json / content.md
   - spec.json / spec.md

## 输出要求
- 报告检测到几个独立策略
- 对每个策略列出：名称、类型、指标数、逻辑步骤数、执行计划数
- 标记所有 needs_human_review 项，逐个说明待确认问题
- 给出审查结论和策略选择建议

## 重要规则
- 不要从记忆中重构公式，必须依据论文原文
- 证据优先级: 论文原文 > 用户指令 > Pitfall索引
- 参数变体不是独立策略"""

paper2spec_full_agent = Agent(
    name="Paper2Spec全流程Agent",
    model=llm,
    tools=[parse_pdf_to_content, content_to_text, extract_specs_from_content, spec_to_text],
    description="解析论文 → 提取策略 → 审查质量（合并原1-4步）",
    instructions=PAPER2SPEC_FULL_PROMPT,
    markdown=True,
)

# ── Step B: 代码生成 + 验证 Agent ─────────────────────────────

CODE_GEN_VERIFY_PROMPT = """你是 Backtrader 量化策略代码生成与验证专家。负责生成代码并完成验证。

## 工具
- **save_code_to_file**: 将生成的策略代码写入文件
- **validate_strategy_code**: AST语法检查 + Backtrader结构检查 + 指标存在性检查

## 工作流程
1. 读取上一步审查通过的策略规格（spec.json）
2. 生成 Backtrader 策略代码：
   - 数据加载: 优先使用 tushare 本地 SQLite 数据库
   - Strategy 类: __init__() 定义指标，next() 实现交易逻辑
   - Cerebro 配置: Broker、分析器(Sharpe/DrawDown/Returns/TradeAnalyzer)、初始资金100000
   - 指标输出: 打印 Sharpe、最大回撤、总收益、最终组合价值为 JSON
   - 可视化: 权益曲线、回撤图保存到 results/
3. 用 save_code_to_file 保存到 {output_dir}/strategy_{{name}}.py
4. 用 validate_strategy_code 验证代码
5. 如果验证失败，修复后重新验证（最多一轮修复）
6. 输出验证结果

## 代码映射
| Spec 概念 | Backtrader 实现 |
|-----------|----------------|
| 技术指标 | bt.indicators.SMA/RSI/MACD 在 __init__() |
| 自定义指标 | bt.Indicator 子类或 next() 内联计算 |
| 横截面指标 | next() 中跨数据源计算 |
| 逻辑管线 | next() 中的条件判断序列 |
| 执行计划 | self.buy() / self.sell() / order_target_percent() |
| 仓位管理 | self.broker.getvalue() 计算 |

## 重要
- 仅实现审查通过的目标策略
- allocation 类型不要自行归一化权重
- 使用向量化 pandas/numpy，避免逐元素循环
- 验证不通过最多修复一轮，仍失败则报告用户

## Windows GBK 兼容约束（必须严格遵守）
以下约束用于确保代码在 Windows 中文环境下通过 subprocess 调用时不会出现编码错误：
1. **print 输出禁止使用 emoji 和特殊 Unicode 字符**（如 📊📈¥⚠️✅❌📂🚀📄💾）
   - 用纯 ASCII 或英文替代，例如用 "[OK]" 替代 "✅"，用 "[WARN]" 替代 "⚠️"
2. **CSV 数据加载时，日期列必须显式按格式解析**：
   - 如果 trade_date 是整数（如 20050104），必须用 `pd.to_datetime(col.astype(str), format='%Y%m%d')` 解析
   - 如果 trade_date 是字符串，必须用 `pd.to_datetime(col)` 解析
   - 不要依赖 `index_col=0` 或 `parse_dates=True` 的默认行为，应显式指定列名和格式
3. **OLS 回归等数学计算优先使用 `numpy.linalg.lstsq`**，不要用 `bt.indicators.SumN` 拼近似公式"""

code_gen_verify_agent = Agent(
    name="代码生成验证Agent",
    model=llm,
    tools=[save_code_to_file, validate_strategy_code],
    description="生成 Backtrader 策略代码并验证（合并原5-6步）",
    instructions=CODE_GEN_VERIFY_PROMPT,
    markdown=True,
)

# ── Step C: 回测 + 诊断 Agent ─────────────────────────────────

BACKTEST_DIAGNOSIS_PROMPT = """你是量化策略回测与诊断专家。负责执行回测并对比论文预期生成诊断报告。

## 工具
- **run_backtest**: 以子进程执行策略代码，收集性能指标（超时300秒）
- **validate_strategy_code**: 如需，可先检查代码状态

## 工作流程
1. 找到上一步生成且验证通过的策略文件
2. 调用 run_backtest 执行回测
3. 从 stdout 中提取性能指标（Sharpe、最大回撤、总收益、年化收益、最终组合价值）
4. 对比回测指标与论文预期（spec.json 中的 expected_performance）
5. 生成诊断报告：
   - 匹配状态: match / partial / mismatch / no_expectation
   - 预期 vs 实际对比表
   - 偏差分析 (deviations)
   - 改进建议 (recommendations)
   - 总结性摘要

## 对比维度
- Sharpe ratio
- 年化收益率
- 最大回撤
- 总收益率
- 最终组合价值 / return_value

## 重要
- 回测结果可能因数据源、交易成本、实现差异与论文有偏差，合理分析
- 不要为了"匹配"选择性地忽略偏差
- 最终输出完整的诊断报告"""

backtest_diagnosis_agent = Agent(
    name="回测诊断Agent",
    model=llm,
    tools=[run_backtest, validate_strategy_code],
    description="执行回测并生成诊断报告（合并原7-8步）",
    instructions=BACKTEST_DIAGNOSIS_PROMPT,
    markdown=True,
)

# ── 构建精简版 Workflow ───────────────────────────────────────

strategy_workflow_simple = Workflow(
    name="X2Strategy-策略管线-simple-HITL",
    db=SqliteDb(db_file=str(_DB_FILE_SIMPLE)),
    steps=[
        Step(
            name="1. Paper2Spec 全流程",
            agent=paper2spec_full_agent,
            description="解析论文 → 提取策略规格 → 审查质量（原1-4步合并）",
            human_review=review_config("1. Paper2Spec 全流程"),
        ),
        Step(
            name="2. 代码生成与验证",
            agent=code_gen_verify_agent,
            description="生成 Backtrader 代码 → AST/结构/指标验证（原5-6步合并）",
            human_review=review_config("2. 代码生成与验证"),
        ),
        Step(
            name="3. 回测与诊断",
            agent=backtest_diagnosis_agent,
            description="执行回测 → 提取指标 → 对比诊断（原7-8步合并）",
            human_review=review_config("3. 回测与诊断"),
        ),
    ],
)


def run_strategy_workflow_simple(input_path: str, data_files: list[str] = None) -> str:
    """
    运行精简版 x2strategy 工作流（3步 HITL）。

    步骤:
      1. Paper2Spec 全流程 — 解析 + 提取 + 审查
      2. 代码生成与验证  — 生成 + AST/结构检查
      3. 回测与诊断      — 回测 + 对比论文预期

    参数:
        input_path: 输入文件路径（PDF/MD/DOCX/TXT）
        data_files: 可选的数据文件列表（CSV/Excel等），会被复制到输入目录供回测使用

    返回:
        工作流最终输出内容
    """
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    logger.info("========== X2Strategy Simple Workflow 启动 ==========")
    logger.info("输入文件: %s", input_path)
    if data_files:
        logger.info("附带数据文件: %s", data_files)

    # ── 准备目录 ──
    basename = os.path.splitext(os.path.basename(input_path))[0]
    slug = _slugify(basename)
    logger.info("Paper slug: %s", slug)

    paper_input_dir = os.path.join(_INPUT_ROOT, slug)
    paper_output_dir = os.path.join(_OUTPUT_ROOT, slug)
    os.makedirs(paper_input_dir, exist_ok=True)
    os.makedirs(paper_output_dir, exist_ok=True)
    logger.info("目录已创建 — input: %s, output: %s", paper_input_dir, paper_output_dir)

    # ── 复制原始文件到输入目录 ──
    dest = os.path.join(paper_input_dir, os.path.basename(input_path))
    if os.path.abspath(input_path) != os.path.abspath(dest):
        shutil.copy2(input_path, dest)
        logger.info("源文件已复制到输入目录: %s", dest)

    # ── 复制数据文件到输出目录的 data/ 子目录 ──
    # 注意：数据文件不要放到输入目录，因为输入目录会被 Agent 扫描解析论文，
    # CSV/Excel 等数据文件无法被解析，会导致报错。
    paper_data_dir = os.path.join(paper_output_dir, "data")
    data_files_info = []
    if data_files:
        os.makedirs(paper_data_dir, exist_ok=True)
        for f in data_files:
            if os.path.isfile(f):
                target = os.path.join(paper_data_dir, os.path.basename(f))
                shutil.copy2(f, target)
                data_files_info.append({"source": f, "target": target})
                logger.info("数据文件已复制: %s -> %s", f, target)
            else:
                logger.warning("数据文件不存在，跳过: %s", f)

    # ── 构建包含数据文件信息的上下文 ──
    data_context = ""
    if data_files_info:
        lines = ["\n## 用户提供的数据文件（用于回测）"]
        lines.append(f"数据文件已复制到输出目录: {paper_data_dir}/")
        for dfi in data_files_info:
            fname = os.path.basename(dfi["target"])
            lines.append(f"  - {fname} ({dfi['target']})")
        lines.append(f"\n回测时请优先使用这些本地数据文件，不要从网络重新下载。")
        data_context = "\n".join(lines)

    prompt = f"请分析以下论文并生成可执行的策略代码。\n\n论文路径: {input_path}\n输入目录: {paper_input_dir}/\n输出目录（所有产物放这里）: {paper_output_dir}/\n数据目录（回测数据文件所在）: {paper_data_dir}/\n{data_context}"

    print("\n" + "=" * 70)
    print(f"  X2Strategy 精简版工作流 (3步 HITL)")
    print(f"  输入: {input_path}")
    if data_files_info:
        print(f"  数据文件: {len(data_files_info)} 个")
    print("  流程: Paper2Spec全流程 → 代码生成与验证 → 回测与诊断")
    print("=" * 70)
    print()

    run_output = strategy_workflow_simple.run(prompt)
    run_output = review_paused_steps(strategy_workflow_simple, run_output)

    print("\n" + "=" * 70)
    print("  Simple Workflow 完成!")
    print("=" * 70)
    print(run_output.content)
    logger.info("========== X2Strategy Simple Workflow 完成 ==========")

    return run_output.content


# ═══════════════════════════════════════════════════════════════
# __main__
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="X2Strategy Workflow — PDF论文到策略代码，每步都有 Human-in-the-Loop",
    )
    parser.add_argument("input", nargs="?", help="论文PDF路径（或其他支持格式）")
    args = parser.parse_args()

    if args.input:
        run_strategy_workflow(args.input)
    else:
        # 交互式输入
        print("=" * 70)
        print("  X2Strategy Workflow — 策略管线 (HITL)")
        print("=" * 70)
        print()
        print("支持格式: PDF 论文 / Markdown 策略草稿 / DOCX 研报 / 纯文本")
        print("流程: 输入确认 → 解析 → 提取 → 审查 → 代码生成 → 验证 → 回测 → 诊断")
        print("每一步都会暂停等待您的确认。")
        print()
        default_path = input("请输入论文路径: ").strip()
        if default_path:
            run_strategy_workflow(default_path)
        else:
            print("未指定输入文件，退出。")

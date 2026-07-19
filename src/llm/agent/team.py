"""
X2Strategy Team Agent
=====================
编排 paper2spec + spec2code 两个子 Agent，完成从PDF论文到可执行策略代码的全流程。

流程:
    PDF 论文 ──→ [Paper2Spec Agent] ──→ PaperContent ──→ StrategySpec[]
                                                              │
                                    [Spec2Code Agent] ◄───────┘
                                          │
                                    strategy.py + 回测结果

输出目录结构:
    result/x2strategy/input/{paper_slug}/
        {paper}.pdf              # 原始PDF
        *.csv / *.xlsx           # 用户上传的数据文件
    result/x2strategy/output/{paper_slug}/
        content.json / content.md         # PaperContent
        spec.json / spec.md               # StrategySpec
        metadata.json                     # 元数据
        strategy_{name}.py                # 生成的策略代码
        backtest_{name}.json              # 回测结果

用法:
    from agent.team import run_x2strategy
    result = run_x2strategy("path/to/paper.pdf")
"""

import os
import sys
import json
import yaml
import re
import shutil
from pathlib import Path

from loguru import logger

from agno.agent import Agent
from agno.run.agent import RunEvent
from agno.run.team import TeamRunEvent
from agno.team import Team
from agno.tools.coding import CodingTools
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

# ——— 路径 & 配置 ————————————————————————————————————————

_CONFIG_PATH = "D:/code/invest/src/config/sysConfig.yaml"

_X2STRATEGY_DIR = Path(__file__).resolve().parent.parent / "skills" / "x2strategy"

def _load_config() -> dict:
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    base_dir = cfg.get("base_dir", "")
    for key in ("input_dir", "output_dir"):
        path = cfg["x2strategy"].get(key, "")
        if path and base_dir and not os.path.isabs(path):
            cfg["x2strategy"][key] = os.path.join(base_dir, path)
    return cfg


def _setup_x2strategy_env():
    """设置 x2strategy 所需的环境变量"""
    if str(_X2STRATEGY_DIR) not in sys.path:
        sys.path.insert(0, str(_X2STRATEGY_DIR))

    cfg = _load_config()
    output_dir = cfg["x2strategy"]["output_dir"]
    os.makedirs(output_dir, exist_ok=True)
    os.environ.setdefault("PAPER2SPEC_LIBRARY_PATH", output_dir)
    os.environ.setdefault("PAPER2SPEC_MODEL", "deepseek/deepseek-chat")


_setup_x2strategy_env()

# ——— 参考文档（注入 Spec2Code Agent 的 system prompt） —————————

def _load_reference_cookbook() -> str:
    """加载指标 cookbook 和 backtrader 模式参考"""
    refs = []
    for name in ("indicator_cookbook.md", "backtrader_patterns.md"):
        path = _X2STRATEGY_DIR / "references" / name
        if path.exists():
            refs.append(f"=== {name} ===\n{path.read_text(encoding='utf-8')}\n")
    return "\n".join(refs)

_BACKTRADER_REFERENCES = _load_reference_cookbook()

# ——— Paper2Spec Agent ————————————————————————————————————

PAPER2SPEC_SYSTEM_PROMPT = """\
你是量化金融论文解析专家。你负责:
1. 调用 parse_pdf_to_content 将PDF论文解析为结构化内容
2. 调用 extract_specs_from_content 从内容中提取策略规格
3. 向用户展示解析结果

PDF解析产出物统一保存到 {output_dir}/{{paper_slug}}/ 目录下:
- content.json: 论文结构化内容
- content.md: 论文内容可读版
- spec.json: 策略规格
- spec.md: 策略规格可读版
- metadata.json: 元数据

完成后告知用户检测到几个策略。"""

paper2spec_agent = Agent(
    name="Paper2Spec",
    model=llm,
    tools=[parse_pdf_to_content, extract_specs_from_content, content_to_text, spec_to_text],
    description="解析PDF论文，提取策略规格",
    instructions=PAPER2SPEC_SYSTEM_PROMPT,
    markdown=True,
)

# ——— Spec2Code Agent ————————————————————————————————————

SPEC2CODE_SYSTEM_PROMPT = """\
你是 Backtrader 量化策略代码生成专家。你负责:
1. 读取 StrategySpec（策略规格 JSON），理解每个策略的指标、信号逻辑、执行计划、风险管理
2. 参考 Backtrader 文档和模式，生成可执行的策略代码

## Backtrader 编码规范参考
{backtrader_refs}

## 工作流程
1. 读取 spec.json，理解策略的全貌
2. 使用 CodingTools.write_file 生成 strategy.py
3. 调用 validate_strategy_code 验证代码
4. 如果验证失败，修复代码后重新验证
5. 验证通过后，调用 run_backtest 执行回测
6. 输出回测结果

## 代码生成要求
- 数据模块使用 tushare 本地 SQLite 数据库读取（参考 data_reader.read_table）
- 信号模块实现 spec 中 logic_pipeline 的每条规则
- 回测模块配置 cerebro，设置初始资金、佣金、滑点
- 合并所有模块为单个可运行 .py 文件
- 每个策略单独保存: strategy_{{name}}.py

## 输出路径
所有产出物保存到 {output_dir}/{{paper_slug}}/ 目录下。""".format(
    output_dir=_load_config()["x2strategy"]["output_dir"],
    backtrader_refs=_BACKTRADER_REFERENCES,
)

spec2code_agent = Agent(
    name="Spec2Code",
    model=llm,
    tools=[CodingTools(), validate_strategy_code, save_code_to_file, run_backtest],
    description="将策略规格生成为可执行 Backtrader 代码，验证并回测",
    instructions=SPEC2CODE_SYSTEM_PROMPT,
    markdown=True,
)

# ——— Team Orchestrator ————————————————————————————————————

TEAM_SYSTEM_PROMPT = """\
你是量化策略研发团队的总协调人。你的团队有两位专家:

1. **Paper2Spec** — 负责解析PDF论文，提取策略规格
2. **Spec2Code** — 负责将策略规格生成为可执行的Backtrader代码并回测

## 标准工作流

### 第一步: 理解用户意图
用户可能提供:
- PDF论文路径或数据文件 → 完整流程
- 已有的 spec.json → 直接从 Spec2Code 开始
- 策略想法描述 → 跳过解析，直接生成代码

### 第二步: 委托 Paper2Spec（如有PDF）
将PDF路径传给 Paper2Spec agent，它会:
- 解析论文 → 提取方法论、数据描述、信号逻辑
- 提取策略规格 → 输出指标、信号规则、执行计划、风控
- 输入文件归档到 {input_dir}/{{paper_slug}}/ 目录
- 所有产出物保存到 {output_dir}/{{paper_slug}}/ 目录

### 第三步: 委托 Spec2Code
拿到 StrategySpec 后传给 Spec2Code agent，它会:
- 读取指标规格和信号逻辑
- 生成 Backtrader 策略代码
- 验证语法和结构
- 执行回测并输出结果到 {output_dir}/{{paper_slug}}/

### 重要规则
- PDF 和用户数据文件放入 {input_dir}/{{paper_slug}}/
- 解析产物、策略代码、回测结果放入 {output_dir}/{{paper_slug}}/
- Paper2Spec 完成后必须向用户展示结果，并立即调用Spec2Code实现全部策略
- Spec2Code 每生成一个策略都展示回测结果
""".format(
    input_dir=_load_config()["x2strategy"]["input_dir"],
    output_dir=_load_config()["x2strategy"]["output_dir"],
)


team = Team(
    name="X2Strategy Team",
    model=llm,
    members=[paper2spec_agent, spec2code_agent],
    instructions=TEAM_SYSTEM_PROMPT,
    markdown=True,
    show_members_responses=True,
    debug_mode=True,
)


# ——— 便捷函数 ————————————————————————————————————————————————

def _slugify(text: str) -> str:
    """标题转文件系统安全名称"""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[-\s]+", "_", text)
    return text[:80].rstrip("_") or "paper"


def _run_team_stream(user_input: str, session_id: str = None) -> "TeamRunOutput":
    """流式执行 team.run，实时打印输出，返回最终响应对象。"""
    stream = team.run(user_input, stream=True, session_id=session_id)

    final_output = None
    for event_obj in stream:
        if hasattr(event_obj, "event") and event_obj.event in (RunEvent.run_content, TeamRunEvent.run_content):
            # 流式内容块，实时打印
            print(event_obj.content, end="", flush=True)
        elif hasattr(event_obj, "event") and event_obj.event in (RunEvent.run_completed, TeamRunEvent.run_completed):
            final_output = event_obj

    if final_output is None:
        raise RuntimeError("Team run 未返回最终结果")

    return final_output


def run_x2strategy(input_path: str, data_files: list[str] = None, *, interactive: bool = True) -> str:
    """
    一键运行完整流程: PDF → 策略代码 → 回测。

    参数:
        input_path: PDF论文路径（或 spec.json 路径）
        data_files: 可选的数据文件列表（CSV等），复制到输入目录
        interactive: 是否进入交互模式（默认 True）。
                     交互模式下，Paper2Spec 解析完后会等待用户在 console 中输入策略选择，
                     然后继续委托 Spec2Code 生成代码。

    返回:
        团队 Agent 的最终响应
    """
    logger.info("========== X2Strategy 流程启动 ==========")
    logger.info("输入文件: {}", input_path)
    logger.info("附带数据文件: {}", data_files)

    if not os.path.isfile(input_path):
        logger.error("文件不存在: {}", input_path)
        return f"文件不存在: {input_path}"

    cfg = _load_config()
    logger.debug("配置加载完成")

    input_dir = cfg["x2strategy"]["input_dir"]
    output_dir = cfg["x2strategy"]["output_dir"]
    logger.info("输入目录: {}", input_dir)
    logger.info("输出目录: {}", output_dir)

    # 推断 paper_slug 并准备目录
    basename = os.path.splitext(os.path.basename(input_path))[0]
    slug = _slugify(basename)
    logger.info("Paper slug: {}", slug)

    paper_input_dir = os.path.join(input_dir, slug)
    paper_output_dir = os.path.join(output_dir, slug)
    os.makedirs(paper_input_dir, exist_ok=True)
    os.makedirs(paper_output_dir, exist_ok=True)
    logger.debug("目录已创建 — input: {}, output: {}", paper_input_dir, paper_output_dir)
    logger.info("Paper 目录已创建 — input: {}", paper_input_dir)
    logger.info("Paper 目录已创建 — output: {}", paper_output_dir)

    # 复制原始文件到输入目录
    dest = os.path.join(paper_input_dir, os.path.basename(input_path))
    if os.path.abspath(input_path) != os.path.abspath(dest):
        shutil.copy2(input_path, dest)
        logger.info("PDF 已复制到输入目录: {}", dest)
    else:
        logger.debug("PDF 已在输入目录中，跳过复制: {}", dest)

    # 复制数据文件到输出目录的 data/ 子目录
    # 注意：数据文件不要放到输入目录，因为输入目录会被 Agent 扫描解析论文，
    # CSV/Excel 等数据文件无法被解析，会导致报错。
    paper_data_dir = os.path.join(paper_output_dir, "data")
    if data_files:
        os.makedirs(paper_data_dir, exist_ok=True)
        logger.info("开始复制数据文件，共 {} 个", len(data_files))
        for f in data_files:
            if os.path.isfile(f):
                target = os.path.join(paper_data_dir, os.path.basename(f))
                shutil.copy2(f, target)
                logger.info("数据文件已复制: {} -> {}", f, target)
            else:
                logger.warning("数据文件不存在，跳过: {}", f)
    else:
        logger.debug("无附带数据文件")

    # 构建 Agent prompt
    prompt = f"""\
请分析以下论文并生成可执行的策略代码。

论文路径: {input_path}
输入目录: {paper_input_dir}/
输出目录: {paper_output_dir}/
数据目录（回测数据文件所在）: {paper_data_dir}/

第一步: 委托 Paper2Spec agent 解析PDF并提取策略，产出物放到输出目录
第二步: 委托 Spec2Code agent 生成代码并回测
"""

    # —— 启动 Team Agent（流式输出） ——
    logger.info("开始执行 Team Agent，委托 Paper2Spec -> Spec2Code 流程...")
    print("\n" + "=" * 72)
    response = _run_team_stream(prompt)
    print("\n" + "=" * 72 + "\n")

    # —— 交互模式：等待用户回复（大模型已在上一轮输出中给出具体提问） ——
    if interactive:
        session_id = response.session_id
        logger.info("进入交互模式，session_id={}", session_id)
        logger.info("输入 q 退出，直接回车跳过")

        while True:
            user_input = input().strip()

            if user_input.lower() == 'q':
                logger.info("用户退出交互模式")
                print("已退出。")
                break

            if not user_input:
                continue

            logger.info("用户输入: {}", user_input)

            print("\n" + "=" * 72)
            response = _run_team_stream(user_input, session_id=session_id)
            print("\n" + "=" * 72 + "\n")

    logger.success("Team Agent 执行完毕")
    logger.info("========== X2Strategy 流程结束 ==========")
    return response.content


if __name__ == "__main__":
    #from agent.team import run_x2strategy
    # 仅PDF
    result = run_x2strategy(r"D:/code/invest/test/基于阻力支撑相对强度（RSRS）的市场择时.pdf")
    # PDF + 数据文件
    #run_x2strategy("path/to/paper.pdf", data_files=["data.csv", "factors.csv"])
    print(result)

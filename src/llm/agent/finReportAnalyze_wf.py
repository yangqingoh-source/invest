"""
财报下载-提取-对比分析 Workflow
================================
基于 agno workflow 框架，分为 3 步：
  1. 下载指定公司/指定报告期的财务报告 PDF
  2. 提取报告中的指定科目（参考 x2strategy 的 PDF/Word 解析能力）
  3. 根据要求对提取的数据进行对比分析

支持 HITL（Human-in-the-Loop）确认机制。

用法:
    from agent.finReportAnalyze_wf import run_fin_report_workflow
    run_fin_report_workflow(
        companies=[{"name": "启明星辰", "code": "002439"}],
        years=[2023, 2024],
        items=["营业收入", "净利润", "总资产", "研发费用"],
    )

或直接运行:
    python src/llm/agent/finReportAnalyze_wf.py
"""

import os
import sys
import re
import json
import time
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

# ── 兼容脚本运行和 PyCharm console ───────────────────────────
try:
    _WF_DIR = Path(__file__).resolve().parent
except NameError:
    _WF_DIR = Path(os.getcwd()) / "src" / "llm" / "agent"

# ── 确保 x2strategy paper2spec 模块可导入 ─────────────────────
_X2STRATEGY_DIR = _WF_DIR.parent / "skills" / "x2strategy"
if str(_X2STRATEGY_DIR) not in sys.path:
    sys.path.insert(0, str(_X2STRATEGY_DIR))

# ── 下载脚本路径 ─────────────────────────────────────────────
_DOWNLOAD_SCRIPT = (
    _WF_DIR.parent / "skills" / "annual-reports-download-skill" / "scripts" / "download_annual_reports.py"
)

# ── agno 框架导入 ────────────────────────────────────────────
from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.workflow import OnReject
from agno.workflow.step import Step
from agno.workflow.types import HumanReview, StepInput, StepOutput
from agno.workflow.workflow import Workflow

from src.llm.model.common_llm import llm

# ── PDF 解析（年报用 fitz 提取全部页面，不限前50页） ─────────────────
import fitz  # PyMuPDF

logger = logging.getLogger(__name__)

# ── 项目根目录 ───────────────────────────────────────────────
_PROJECT_ROOT = (_WF_DIR / ".." / ".." / "..").resolve()

# ── 技能文件目录 ─────────────────────────────────────────────
_SKILLS_DIR = _WF_DIR.parent / "skills" / "finReportContext"

# ── 数据库 & 输出目录 ─────────────────────────────────────────
DB_FILE: Path = _PROJECT_ROOT / "tmp" / "fin_report_wf.db"
_OUTPUT_ROOT = str(_PROJECT_ROOT / "result" / "fin_report")
_ARCHIVE_ROOT = str(_PROJECT_ROOT / "result" / "fin_report" / "archive")

os.makedirs(_OUTPUT_ROOT, exist_ok=True)
os.makedirs(_ARCHIVE_ROOT, exist_ok=True)


# ═══════════════════════════════════════════════════════════════
# 工具函数
# ═══════════════════════════════════════════════════════════════

def safe_name(value: str) -> str:
    """去除文件名中的特殊字符。"""
    return re.sub(r'[<>:"/\\|?*\s]+', "", value)


def normalize_code(code: str) -> str:
    """归一化股票代码为 6 位。"""
    return str(code).strip().split(".")[0].zfill(6)


def market_suffix(code: str) -> str:
    """根据首位判断交易所后缀。"""
    code = normalize_code(code)
    if code.startswith("6"):
        return "SH"
    if code.startswith(("8", "4")):
        return "BJ"
    return "SZ"


def plate_column(code: str):
    """返回 CNInfo 平台/栏目。"""
    code = normalize_code(code)
    if code.startswith(("6", "9")):
        return "sse", "sh"
    if code.startswith(("8", "4")):
        return "bj", "bj"
    return "szse", "sz"


def _download_single_company(
    company: dict,
    year: int,
    output_dir: str,
    overwrite: bool = False,
) -> dict:
    """
    使用 download_annual_reports.py 的核心逻辑下载单家公司年报。

    参数:
        company: {"name": str, "code": str}
        year: 报告年度
        output_dir: 输出根目录
        overwrite: 是否覆盖已有文件

    返回:
        {"公司名称", "股票代码", "报告期间", "本地文件路径", "下载状态", "备注", ...}
    """
    import requests

    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "http://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
    }

    code = normalize_code(company["code"])
    name = company.get("name", "")

    result = {
        "公司名称": name,
        "股票代码": f"{code}.{market_suffix(code)}",
        "报告类型": "年度报告",
        "报告期间": f"{year}年度",
        "公告标题": "",
        "公告日期": "",
        "来源网站": "巨潮资讯网",
        "来源链接": "",
        "本地文件路径": "",
        "下载状态": "失败",
        "备注": "",
    }

    folder = Path(output_dir) / f"{code}_{safe_name(name)}"
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / f"{code}_{safe_name(name)}_{year}_年度报告.pdf"

    # 如果已存在且不覆盖，直接返回
    if not overwrite and pdf_path.exists() and pdf_path.stat().st_size > 0:
        result["本地文件路径"] = str(pdf_path)
        result["下载状态"] = "成功（缓存）"
        result["备注"] = "文件已存在，跳过下载"
        logger.info("跳过下载（已有文件）: %s", pdf_path)
        return result

    def _post(url, data):
        for attempt in range(3):
            try:
                resp = requests.post(url, headers=HEADERS, data=data, timeout=30)
                if resp.status_code == 200:
                    return resp
            except requests.RequestException:
                pass
            time.sleep(1 + attempt)
        return None

    # 1. topSearch 获取 orgId
    try:
        resp = _post(
            "http://www.cninfo.com.cn/new/information/topSearch/query",
            {"keyWord": code, "maxNum": 10},
        )
        org_id = None
        if resp:
            for item in resp.json():
                if item.get("code") == code:
                    org_id = item.get("orgId")
                    name = item.get("zwjc") or name
                    break
    except Exception as e:
        result["备注"] = f"topSearch 失败: {e}"
        logger.warning("topSearch 失败: %s", e)
        return result

    # 2. 查询公告
    column, plate = plate_column(code)
    start = f"{year + 1}-01-01"
    end = f"{year + 1}-12-31"
    data = {
        "pageNum": 1,
        "pageSize": 30,
        "column": column,
        "tabName": "fulltext",
        "plate": plate,
        "stock": f"{code},{org_id}" if org_id else code,
        "secid": "",
        "category": "",
        "trade": "",
        "seDate": f"{start}~{end}",
        "sortName": "",
        "sortType": "",
        "isHLtitle": "true",
    }
    keys = [f"{year}年年度报告", f"{year}年度报告", f"{year}年年报"]
    announcements = []
    for key in keys:
        data["searchkey"] = key
        resp = _post("http://www.cninfo.com.cn/new/hisAnnouncement/query", data)
        if resp:
            announcements.extend(resp.json().get("announcements") or [])

    # 3. 筛选正文（排除摘要、问询函等）
    exclude_words = ["摘要", "问询函", "回复", "专项说明", "取消", "提示性公告", "披露提示", "已取消"]
    seen = set()
    candidates = []
    for ann in announcements:
        title = re.sub(r"<.*?>", "", ann.get("announcementTitle") or "")
        ann_id = ann.get("announcementId") or ann.get("id") or title
        if ann_id in seen:
            continue
        seen.add(ann_id)
        if any(word in title for word in exclude_words):
            continue
        if "更正公告" in title:
            continue
        if str(year) in title and ("年度报告" in title or "年报" in title):
            candidates.append(ann)

    if not candidates:
        result["备注"] = f"未查询到匹配的 {year} 年报公告"
        logger.warning(result["备注"])
        return result

    candidates.sort(
        key=lambda item: (
            1 if "更正" in re.sub(r"<.*?>", "", item.get("announcementTitle") or "") else 0,
            item.get("announcementTime") or 0,
        ),
        reverse=True,
    )
    report = candidates[0]

    title = re.sub(r"<.*?>", "", report.get("announcementTitle") or "")
    pub_ts = report.get("announcementTime")
    pub_date = datetime.fromtimestamp(pub_ts / 1000).strftime("%Y-%m-%d") if pub_ts else ""
    adjunct_url = report.get("adjunctUrl", "")

    # 4. 下载 PDF
    if adjunct_url:
        import requests as req
        source_url = "http://static.cninfo.com.cn/" + adjunct_url
        try:
            resp = req.get(source_url, headers=HEADERS, timeout=60)
            resp.raise_for_status()
            pdf_path.write_bytes(resp.content)
            result["本地文件路径"] = str(pdf_path)
            result["来源链接"] = source_url
            result["公告标题"] = title
            result["公告日期"] = pub_date
            result["下载状态"] = "成功"
            logger.info("下载成功: %s -> %s", title, pdf_path)
        except Exception as e:
            result["备注"] = f"PDF下载失败: {e}"
            logger.error(result["备注"])
    else:
        result["备注"] = "公告缺少 adjunctUrl"

    return result


def load_company_skill(company_name: str) -> Optional[dict]:
    """
    加载指定公司的财报提取技能文件。

    技能文件位于 finReportContext/{公司名}.json，定义了该公司的年报中
    需要从哪些章节提取哪些表格/注释条目。

    参数:
        company_name: 公司名称（如 "中国平安"）

    返回:
        技能字典，包含 extraction_sections 等字段；如果文件不存在则返回 None

    技能文件 JSON 格式:
        {
            "company": "中国平安",
            "description": "...",
            "extraction_sections": [
                {
                    "chapter": "业绩综述 保险资金投资组合",
                    "items": [
                        {"type": "table", "name": "投资组合（按投资品种）"},
                        ...
                    ]
                },
                ...
            ]
        }
    """
    skill_file = Path(_SKILLS_DIR) / f"{company_name}.json"
    if not skill_file.is_file():
        logger.info("未找到公司 %s 的技能文件: %s", company_name, skill_file)
        return None
    try:
        skill = json.loads(skill_file.read_text(encoding="utf-8"))
        logger.info("已加载公司 %s 的技能文件: %s，共 %d 个提取章节",
                     company_name, skill_file, len(skill.get("extraction_sections", [])))
        return skill
    except Exception as e:
        logger.warning("加载技能文件失败: %s, 错误: %s", skill_file, e)
        return None


# ═══════════════════════════════════════════════════════════════
# HumanReview 配置
# ═══════════════════════════════════════════════════════════════

def review_config(step_name: str, max_retries: int = 3) -> HumanReview:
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
# Step 0: 意图分析与问题重写 (Agent)
# ═══════════════════════════════════════════════════════════════

_INTENT_ANALYSIS_PROMPT = """你是财务分析意图理解专家。用户会用自然语言描述一个财务报告分析需求，
你需要从这段话中提取出结构化参数，供后续的下载和解析步骤使用。

## 任务
解析用户的自然语言问题，提取以下信息：

1. **公司列表 (companies)**: 识别问题中提到的所有公司名称和对应的股票代码。
   - 以下为 A 股及港股保险类上市公司（你可根据常识补充）：
     - 中国平安 (A): 601318, (H): 02318
     - 中国太保 (A): 601601, (H): 02601
     - 中国人寿 (A): 601628, (H): 02628
     - 中国人保 (A): 601319, (H): 01339
     - 新华保险 (A): 601336, (H): 01336
     - 中国再保险 (H): 01508
     - 中国太平 (H): 00966
     - 阳光保险 (H): 06963
     - 众安在线 (H): 06060
     - 如果只提到了公司简称，请尝试推断代码；如果无法推断，代码留空。
     - 如果用户提到"所有上市险企"等泛指，请展开为具体公司列表。
     - 默认只查找 A 股代码，除非用户明确提到港股。

2. **报告年度 (years)**: 提取问题中的年份。
   - "25年"、"2025年"、"去年"（当前 2026 年则去年=2025）→ [2025]
   - "近三年" → [2023, 2024, 2025]
   - 如果未明确说，默认当前年份 2025

3. **提取科目 (items)**: 提取用户关心的各种资产分类的收益率和占比指标。
   - 包括但不限于以下科目和指标:
     - 资产分类: 权益类资产、固收类资产、股票、债券、基金、长期股权投资、投资性房地产、
       定期存款、债权投资计划、理财产品、信托计划、其他投资资产
     - 各类资产的投资金额、占总资产比例、投资收益率、已实现收益、未实现收益
     - 总投资收益率、净投资收益率、综合投资收益率
     - 资产配置: 投资资产总额、各分类资产账面价值、各分类资产占比、各分类资产收益率
   - 提取这些关键词及它们之间的计算关系（如"比例"意味着需要同时提取分子和分母，
     "收益率"意味着需要提取收益额和投资本金）
   - **注意**: items 只作为补充参考。具体的提取章节和表格将由技能文件
     (finReportContext/{公司名}.json) 指定，如果存在对应技能文件，
     分析 Agent 会优先按照技能文件中指定的章节/表格精确提取。

4. **分析焦点 (analysis_focus)**: 一句话概括用户的核心分析意图，指导后续对比分析步骤。

5. **问题重写 (rewritten_question)**: 将用户的自然语言问题重写为更明确的表述，
   明确分析维度（同比/横向/结构分析等）。

## 输出格式
严格输出以下 JSON 格式（不要包含其他文字）：
```json
{
  "companies": [{"name": "公司名", "code": "股票代码"}, ...],
  "years": [2025],
  "items": ["科目1", "科目2", ...],
  "analysis_focus": "一句话概括分析焦点",
  "rewritten_question": "重写后的问题表述"
}
```

## 示例
用户输入: "请帮我分析下中国太保和中国平安2025年年报中权益和固收部分的资产配置比例"
输出:
```json
{
  "companies": [{"name": "中国太保", "code": "601601"}, {"name": "中国平安", "code": "601318"}],
  "years": [2025],
  "items": ["总资产", "权益类资产", "固收类资产", "股票投资", "债券投资", "交易性金融资产", "可供出售金融资产", "持有至到期投资", "投资性房地产", "长期股权投资", "保险业务收入", "投资收益"],
  "analysis_focus": "对比两家保险公司的权益和固收资产配置比例及结构差异",
  "rewritten_question": "比较中国太保(601601)和中国平安(601318)在2025年年报中披露的权益类资产与固收类资产的配置金额、占总资产比例，以及配置结构差异"
}
```"""

_ANALYSIS_RESULT_FILE = str(_PROJECT_ROOT / "result" / "fin_report" / "analysis_result.json")


def _analyze_intent(question: str) -> dict:
    """
    独立调用 LLM 解析用户自然语言问题，返回结构化参数。

    使用临时 Agent 调用 LLM（agno DeepSeek 模型不支持直接 .invoke()）。

    返回:
        {"companies": [...], "years": [...], "items": [...], "analysis_focus": "...", "rewritten_question": "..."}
    """
    prompt = _INTENT_ANALYSIS_PROMPT + f"\n\n用户输入: {question}\n\n请严格输出 JSON，不要包含任何其他文字。"
    try:
        # 创建临时 Agent 调用 LLM
        temp_agent = Agent(
            name="意图分析",
            model=llm,
            tools=[],
            description="意图分析",
            instructions=prompt,
            markdown=True,
        )
        response = temp_agent.run(question)
        text = response.content if hasattr(response, "content") else str(response)
        text = text.strip()
        # 去掉可能的 markdown 代码块包裹
        if text.startswith("```"):
            lines = text.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        result = json.loads(text)
        logger.info("意图分析完成: companies=%s, years=%s", result.get("companies"), result.get("years"))

        # 加载公司技能文件：如果公司有对应的技能文件，使用技能文件中的 extraction_sections
        # 代替 LLM 生成的 items
        extraction_plan = None
        for company in result.get("companies", []):
            name = company.get("name", "")
            if name:
                skill = load_company_skill(name)
                if skill and skill.get("extraction_sections"):
                    extraction_plan = skill.get("extraction_sections")
                    logger.info("使用技能文件提取方案: %s (共 %d 个章节)",
                                 name, len(extraction_plan))
                    break  # 使用第一个匹配的技能文件

        result["extraction_plan"] = extraction_plan

        # 保存到文件供后续查看
        Path(_ANALYSIS_RESULT_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except Exception as e:
        logger.error("意图分析失败: %s", e)
        raise RuntimeError(f"意图分析失败: {e}")


# ═══════════════════════════════════════════════════════════════
# Step 1: 下载公司财务报告 (executor)
# ═══════════════════════════════════════════════════════════════

def step_download_reports(step_input: StepInput) -> StepOutput:
    """
    从 workflow_message 中读取结构化参数，下载年度报告 PDF。

    workflow_message 格式:
      {"companies": [...], "years": [...], "items": [...], "analysis_focus": "...", "rewritten_question": "..."}

    输出:
      manifest.json 格式，包含所有下载任务的状态和本地路径
    """
    raw = step_input.input or getattr(step_input, "workflow_message", "") or "{}"
    try:
        params = json.loads(raw)
    except json.JSONDecodeError:
        params = {}

    companies = params.get("companies", [])
    years = params.get("years", [])
    items = params.get("items", [])
    analysis_focus = params.get("analysis_focus", "")
    rewritten_question = params.get("rewritten_question", "")
    extraction_plan = params.get("extraction_plan", None)

    if not companies:
        return StepOutput(
            step_name="1. 下载财务报告",
            content=json.dumps({"error": "未指定公司列表 (companies)", "status": "failed"}, ensure_ascii=False, indent=2),
            success=False,
        )
    if not years:
        return StepOutput(
            step_name="1. 下载财务报告",
            content=json.dumps({"error": "未指定报告年度列表 (years)", "status": "failed"}, ensure_ascii=False, indent=2),
            success=False,
        )

    logger.info("开始下载: %d 家公司, %d 个年度: %s", len(companies), len(years), years)

    # 归一化公司代码（AI 可能返回空代码）
    normalized_companies = []
    for c in companies:
        code = normalize_code(c.get("code", ""))
        normalized_companies.append({"name": c.get("name", ""), "code": code})

    output_dir = Path(_ARCHIVE_ROOT)
    output_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    success_count = 0
    fail_count = 0

    for company in normalized_companies:
        for year in years:
            row = _download_single_company(company, year, str(output_dir), overwrite=False)
            rows.append(row)
            if row["下载状态"].startswith("成功"):
                success_count += 1
            else:
                fail_count += 1
            time.sleep(1.0)  # 礼貌节流

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "task": f"财务报告下载 - 公司数:{len(companies)}, 年度:{years}",
        "total": len(rows),
        "success": success_count,
        "failed": fail_count,
        "output_dir": str(output_dir),
        "analysis_focus": analysis_focus,
        "items": items,
        "extraction_plan": extraction_plan,
        "reports": rows,
    }

    # 保存 manifest
    manifest_path = output_dir / f"fin_report_manifest_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)

    content = json.dumps(manifest, ensure_ascii=False, indent=2)
    logger.info("Step 1 完成: 成功 %d, 失败 %d", success_count, fail_count)

    return StepOutput(
        step_name="1. 下载财务报告",
        content=content,
        success=(fail_count == 0),
    )


# ═══════════════════════════════════════════════════════════════
# Step 2: 提取 PDF 文本 (executor)
# ═══════════════════════════════════════════════════════════════

# 文本暂存目录和上下文文件
_TEXT_CACHE_DIR = str(_PROJECT_ROOT / "result" / "fin_report" / "text_cache")
_CONTEXT_FILE = str(_PROJECT_ROOT / "result" / "fin_report" / "text_cache" / "analysis_context.json")

def step_extract_pdf_text(step_input: StepInput) -> StepOutput:
    """
    从下载的 PDF 中提取文本，保存到缓存文件，同时写入 context.json。

    Step 3 的 Agent 通过 read_analysis_context / read_report_text 工具读取数据。
    """
    os.makedirs(_TEXT_CACHE_DIR, exist_ok=True)

    # 从 Step 1 manifest 中读取 items、analysis_focus、reports
    manifest_raw = step_input.get_step_content("1. 下载财务报告") or "{}"
    try:
        manifest = json.loads(manifest_raw) if isinstance(manifest_raw, str) else manifest_raw
    except (json.JSONDecodeError, TypeError):
        manifest = {}
    items = manifest.get("items", [])
    analysis_focus = manifest.get("analysis_focus", "")
    extraction_plan = manifest.get("extraction_plan", None)
    reports = manifest.get("reports", [])

    # rewritten_question 从 manifest 或 analysis_result 文件获取
    rewritten_question = manifest.get("rewritten_question", "")
    if not rewritten_question and os.path.isfile(_ANALYSIS_RESULT_FILE):
        try:
            ar = json.loads(Path(_ANALYSIS_RESULT_FILE).read_text(encoding="utf-8"))
            rewritten_question = ar.get("rewritten_question", "")
        except Exception:
            pass

    text_files = []
    for report in reports:
        company_name = report.get("公司名称", "")
        code = report.get("股票代码", "")
        year_label = report.get("报告期间", "")
        pdf_path = report.get("本地文件路径", "")

        if not pdf_path or not os.path.isfile(pdf_path):
            text_files.append({
                "公司名称": company_name,
                "股票代码": code,
                "报告年度": year_label,
                "text_file": "",
                "提取状态": "失败",
                "备注": f"PDF 文件不存在: {pdf_path}",
            })
            continue

        # 生成文本缓存文件名
        safe_label = safe_name(f"{code}_{company_name}_{year_label}")
        text_file = os.path.join(_TEXT_CACHE_DIR, f"{safe_label}.txt")

        try:
            # 使用 fitz 提取全部页面文本（x2strategy PDFExtractor 仅提取前50页，
            # 而保险公司年报关键数据（如投资组合、收益率）常在50页之后）
            doc = fitz.open(pdf_path)
            pages_text = []
            for page in doc:
                pages_text.append(page.get_text())
            doc.close()
            text = "\n\n".join(pages_text)
            # 年报全部页面文本量巨大（可达 100万+ 字符），保留 200 万字符上限
            text_truncated = text[:2000000] if len(text) > 2000000 else text
            Path(text_file).write_text(text_truncated, encoding="utf-8")

            text_files.append({
                "公司名称": company_name,
                "股票代码": code,
                "报告年度": year_label,
                "text_file": text_file,
                "原文字符数": len(text),
                "缓存字符数": len(text_truncated),
                "提取状态": "成功",
            })
            logger.info("PDF 文本提取成功: %s → %s (%d chars)", pdf_path, text_file, len(text))
        except Exception as e:
            text_files.append({
                "公司名称": company_name,
                "股票代码": code,
                "报告年度": year_label,
                "text_file": "",
                "提取状态": "失败",
                "备注": str(e),
            })
            logger.error("PDF 提取失败: %s, 错误: %s", pdf_path, e)

    success_count = sum(1 for f in text_files if f["提取状态"] == "成功")

    result = {
        "items": items,
        "analysis_focus": analysis_focus,
        "extraction_plan": extraction_plan,
        "rewritten_question": rewritten_question,
        "text_file_count": len(text_files),
        "success_count": success_count,
        "text_files": text_files,
        "context_file": _CONTEXT_FILE,
    }

    # 将完整上下文写入文件，供 Agent 通过工具读取
    Path(_CONTEXT_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("上下文文件已写入: %s", _CONTEXT_FILE)

    content = json.dumps(result, ensure_ascii=False, indent=2)
    logger.info("Step 2 完成: 提取 %d/%d 个 PDF 文本", success_count, len(text_files))

    return StepOutput(
        step_name="2. 提取 PDF 文本",
        content=content,
        success=(success_count > 0),
    )


# ═══════════════════════════════════════════════════════════════
# Step 3 工具函数
# ═══════════════════════════════════════════════════════════════

def read_analysis_context() -> str:
    """
    读取分析上下文。返回 JSON，包含：
      - items: 需要提取的科目/指标列表
      - analysis_focus: 分析焦点描述
      - rewritten_question: 重写后的分析问题
      - extraction_plan: 结构化提取方案（来自技能文件），为 null 时使用 items 模糊搜索
      - text_files: 各公司年报文本缓存文件信息（含 text_file 路径、公司名称、股票代码等）

    Agent 必须先调用此函数获取分析参数和文本文件路径，再用 read_report_text 读取各家年报原文。
    """
    if not os.path.isfile(_CONTEXT_FILE):
        return json.dumps({"error": f"上下文文件不存在: {_CONTEXT_FILE}", "text_files": [], "items": []}, ensure_ascii=False)
    try:
        return Path(_CONTEXT_FILE).read_text(encoding="utf-8")
    except Exception as e:
        return json.dumps({"error": str(e), "text_files": [], "items": []}, ensure_ascii=False)


def read_report_text(text_file: str) -> str:
    """读取缓存的年报文本文件内容。

    参数:
        text_file: 文本文件路径（来自 read_analysis_context 返回中 text_files[].text_file）

    返回:
        文件全文内容
    """
    if not text_file:
        return "[错误] 未提供文本文件路径"
    if not os.path.isfile(text_file):
        return f"[错误] 文本文件不存在: {text_file}"
    try:
        return Path(text_file).read_text(encoding="utf-8")
    except Exception as e:
        return f"[错误] 读取文本文件失败: {e}"


# ═══════════════════════════════════════════════════════════════
# Step 3: 对比分析 (Agent)
# ═══════════════════════════════════════════════════════════════

_COMPARE_ANALYSIS_PROMPT = """你是保险行业财务分析专家。请按以下步骤完成年报对比分析。

## 操作步骤（必须严格按顺序执行）

### 第1步: 获取分析上下文
**必须先调用 `read_analysis_context()`** 函数获取分析参数。
此函数返回 JSON，包含：
- `items`: 需要提取的科目/指标列表
- `analysis_focus`: 用户的分析焦点
- `rewritten_question`: 重写后的分析问题
- `extraction_plan`: **结构化提取方案**（来自技能文件 finReportContext/{公司名}.json）。
  如果此字段不为 null，则优先按照其中指定的章节和表格精确提取数据，
  而非使用 items 进行模糊关键词搜索。格式:
  [
    {
      "chapter": "章节名称",
      "subsection": "子章节名称（可选）",
      "items": [
        {"type": "table/note", "name": "表格或注释名称", "description": "说明"}
      ]
    }
  ]
- `text_files`: 各公司年报缓存文件列表（每项含 公司名称、股票代码、text_file 路径、提取状态）
如果没有这些参数，后续步骤无法开展。

### 第2步: 读取年报原文
对 text_files 中提取状态为"成功"的每家公司，调用 `read_report_text(text_file)` 读取其年报文本。

### 第3步: 从文本中提取数据

**优先级规则**: 如果上下文中有 `extraction_plan`（不为 null），则严格按照 extraction_plan 中指定的章节和表格名称进行精确提取；否则使用 `items` 中的科目关键词进行模糊搜索。

#### 方式 A: 使用 extraction_plan（优先）
- 对 extraction_plan 中的每个章节，在年报文本中定位对应位置
- 先搜索 chapter 关键词（如"业绩综述 保险资金投资组合"）定位章节起始位置
- 如有 subsection（如"八、合并财务报表主要项目注释（续）"），继续精确定位子章节
- 在定位到的章节中，按 items[].name 逐一查找对应表格或注释条目
- 完整提取每个表格/注释中的数据，不要截断

#### 方式 B: 使用 items 关键词搜索（fallback）
- 在每家公司的年报文本中搜索对应科目关键词
- 保险公司的投资组合数据通常在"投资组合分析""资产配置""投资收益"等章节
- 搜索关键词如"权益类资产""固收类资产""股票""债券""投资收益率"等定位数据
- 提取金额（单位：元）、比例（%）、收益率（%）等数值

#### 通用规则
- 金额可能有千分位分隔符（如 1,234,567,890），需正确解析
- 默认使用合并报表数据，提取本期（本报告期）数据
- 如果名称不完全匹配，尝试模糊匹配；未找到则标注"未提取到"

### 第4步: 对比分析
按以下维度对比：
- **资产配置比例**: 各类资产占总资产/总投资资产的比例
- **配置结构差异**: 两家公司在资产大类上的配置偏好差异
- **收益率对比**: 总投资收益率、净投资收益率、各类资产收益率
- **横向对比**: 同一维度下两家公司的差异

### 第5步: 生成报告
```
# 财务分析报告

## 1. 概览
- 分析范围：公司A vs 公司B，年度
- 分析焦点：...
- 数据来源：巨潮资讯网年报 PDF

## 2. 关键发现
（3-5 条最重要发现）

## 3. 详细对比表
| 科目 | 公司A | 公司B | 差异 |
|------|-------|-------|------|
| ...（金额 + 比例）...

## 4. 深入分析
（详细解读）

## 5. 综合评价与建议
```

## 注意事项
- 数值用合适单位（亿元、万元等），比例用百分比保留 1-2 位小数
- 不编造数据，所有数值必须来自 PDF 文本原文
- 无法提取的数据明确说明
- **最重要**: 必须先调用 read_analysis_context()，否则将没有任何分析参数和文件路径"""

compare_analysis_agent = Agent(
    name="对比分析Agent",
    model=llm,
    tools=[read_analysis_context, read_report_text],
    description="读取年报文本并完成多维度财务对比分析",
    instructions=_COMPARE_ANALYSIS_PROMPT,
    markdown=True,
)


# ═══════════════════════════════════════════════════════════════
# 构建 Workflow
# ═══════════════════════════════════════════════════════════════

fin_report_workflow = Workflow(
    name="财报下载-提取-对比分析",
    db=SqliteDb(db_file=str(DB_FILE)),
    steps=[
        Step(
            name="1. 下载财务报告",
            executor=step_download_reports,
            description="从巨潮资讯网下载指定公司、指定年度的年报 PDF",
            human_review=review_config("1. 下载财务报告"),
        ),
        Step(
            name="2. 提取 PDF 文本",
            executor=step_extract_pdf_text,
            description="从下载的年报 PDF 中提取文本内容",
            human_review=review_config("2. 提取 PDF 文本"),
        ),
        Step(
            name="3. 对比分析",
            agent=compare_analysis_agent,
            description="根据用户要求对提取的数据进行多维度对比分析",
            human_review=review_config("3. 对比分析"),
        ),
    ],
)


# ═══════════════════════════════════════════════════════════════
# CLI 交互
# ═══════════════════════════════════════════════════════════════

def review_paused_steps(workflow: Workflow, run_output):
    """
    处理 Workflow 暂停状态，让用户逐步骤确认输出。
    """
    while run_output.is_paused:
        output_reviews = getattr(run_output, "steps_requiring_output_review", None) or []
        if not output_reviews:
            raise RuntimeError("Workflow 暂停，但未找到 output-review 需求。")

        for req in output_reviews:
            step_name = getattr(req, "step_name", "未知步骤")
            content = getattr(req, "output", "")

            # 截断过长内容
            content_preview = content
            if len(content) > 2000:
                content_preview = content[:2000] + "\n\n... (内容过长，已截断)"

            print(f"\n{'='*60}")
            print(f"  [{step_name}] 输出：")
            print(f"{'='*60}")
            print(content_preview)
            print(f"{'='*60}")

            while True:
                action = input("\n[a] 确认继续  [r] 退回修改  [e] 编辑输出\n> ").strip().lower()
                if action in ("a", "approve"):
                    req.action = "approve"
                    break
                elif action in ("r", "reject"):
                    feedback = input("请输入修改意见: ").strip()
                    req.action = "reject"
                    req.feedback = feedback
                    break
                elif action in ("e", "edit"):
                    print("请在下方编辑输出内容，输入单独一行 '.' 结束：")
                    lines = []
                    while True:
                        line = input()
                        if line.strip() == ".":
                            break
                        lines.append(line)
                    req.action = "approve"
                    req.edited_output = "\n".join(lines)
                    break
                else:
                    print("无效输入，请重新选择。")

        run_output = workflow.submit_review(run_output.run_id, output_reviews)
    return run_output


def run_fin_report_workflow(companies: list[dict], years: list[int], items: Optional[list[str]] = None) -> str:
    """
    一键运行财报下载-提取-对比分析工作流。

    参数:
        companies: 公司列表，每项 {"name": "公司名", "code": "股票代码"}
                   例如 [{"name": "启明星辰", "code": "002439"}, {"name": "奇安信", "code": "688561"}]
        years: 报告年度列表，例如 [2023, 2024]
        items: 要提取的科目列表，例如 ["营业收入", "净利润", "总资产", "研发费用"]
               如果为 None，默认提取常用科目

    返回:
        工作流最终输出内容
    """
    if items is None:
        items = ["营业收入", "净利润", "总资产", "净资产", "研发费用", "经营活动现金流净额"]

    # 规范化公司列表
    normalized_companies = []
    for c in companies:
        if isinstance(c, str):
            # 格式: "公司名:代码"
            if ":" in c:
                name, code = c.split(":", 1)
                normalized_companies.append({"name": name.strip(), "code": normalize_code(code)})
            else:
                raise ValueError(f"公司格式错误 (需要 '名称:代码'): {c}")
        elif isinstance(c, dict):
            normalized_companies.append({
                "name": c.get("name", ""),
                "code": normalize_code(c.get("code", "")),
            })
        else:
            raise ValueError(f"不支持的公司参数类型: {type(c)}")

    input_data = json.dumps({
        "companies": normalized_companies,
        "years": [int(y) for y in years],
        "items": items,
    }, ensure_ascii=False)

    # workflow_message 传入初始参数，供 Step 1 使用
    logger.info("========== 财报分析 Workflow 启动 ==========")
    logger.info("公司: %s", [f"{c['name']}({c['code']})" for c in normalized_companies])
    logger.info("年度: %s", years)
    logger.info("科目: %s", items)

    # 保存任务参数
    task_dir = Path(_ARCHIVE_ROOT) / f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    task_dir.mkdir(parents=True, exist_ok=True)
    task_file = task_dir / "task_params.json"
    task_file.write_text(input_data, encoding="utf-8")

    # 运行 workflow（workflow_message 会在 Step 中被 step_input.input 或 step_input.workflow_message 读取）
    run_output = fin_report_workflow.run(input_data)
    run_output = review_paused_steps(fin_report_workflow, run_output)

    logger.info("========== 财报分析 Workflow 完成 ==========")
    return run_output.content or "Workflow 完成，但无最终输出。"


def _normalize_intent_output(raw_output: str) -> dict:
    """从 Agent 输出中提取 JSON（兼容 markdown 代码块包裹）。"""
    text = raw_output.strip()
    # 去掉可能的 markdown ```json ... ``` 包裹
    if text.startswith("```"):
        lines = text.split("\n")
        # 去掉首行的 ```json 和末行的 ```
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return json.loads(text)


def run_fin_report_workflow_with_question(question: str) -> str:
    """
    使用自然语言问题运行财报分析工作流。

    流程:
      0. 意图分析：LLM 解析问题 → 公司/年度/科目结构化参数
      1. 下载报告：根据参数从巨潮资讯网下载年报 PDF
      2. 提取文本：从 PDF 中提取文本并缓存
      3. 对比分析：Agent 读取文本并生成分析报告

    参数:
        question: 用户的自然语言问题

    返回:
        工作流最终分析结果
    """
    logger.info("========== 财报分析 Workflow（自然语言）启动 ==========")
    logger.info("用户问题: %s", question)

    # Step 0: 意图分析（独立调用 LLM，不经过 workflow）
    intent = _analyze_intent(question)

    # 归一化公司代码
    companies = intent.get("companies", [])
    normalized_companies = [{"name": c.get("name", ""), "code": normalize_code(c.get("code", ""))} for c in companies]

    input_data = json.dumps({
        "companies": normalized_companies,
        "years": intent.get("years", []),
        "items": intent.get("items", []),
        "analysis_focus": intent.get("analysis_focus", ""),
        "rewritten_question": intent.get("rewritten_question", ""),
        "extraction_plan": intent.get("extraction_plan", None),
    }, ensure_ascii=False)

    # 保存任务参数
    task_dir = Path(_ARCHIVE_ROOT) / f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "task_question.txt").write_text(question, encoding="utf-8")
    (task_dir / "task_params.json").write_text(input_data, encoding="utf-8")

    # 运行 workflow
    run_output = fin_report_workflow.run(input_data)
    run_output = review_paused_steps(fin_report_workflow, run_output)

    logger.info("========== 财报分析 Workflow（自然语言）完成 ==========")
    return run_output.content or "Workflow 完成，但无最终输出。"


def run_fin_report_workflow_with_question_noninteractive(question: str) -> str:
    """
    非交互模式：使用自然语言问题运行财报分析工作流。

    自动执行全流程，跳过人工确认。
    """
    logger.info("========== 财报分析 Workflow（自然语言+非交互）启动 ==========")
    logger.info("用户问题: %s", question)

    # Step 0: 意图分析（独立调用 LLM）
    intent = _analyze_intent(question)
    companies = intent.get("companies", [])
    normalized_companies = [{"name": c.get("name", ""), "code": normalize_code(c.get("code", ""))} for c in companies]

    input_data = json.dumps({
        "companies": normalized_companies,
        "years": intent.get("years", []),
        "items": intent.get("items", []),
        "analysis_focus": intent.get("analysis_focus", ""),
        "rewritten_question": intent.get("rewritten_question", ""),
        "extraction_plan": intent.get("extraction_plan", None),
    }, ensure_ascii=False)

    run_output = fin_report_workflow.run(input_data)
    run_output = _auto_approve_all(fin_report_workflow, run_output)

    logger.info("========== 财报分析 Workflow（自然语言+非交互）完成 ==========")
    return run_output.content or "Workflow 完成，但无最终输出。"


def _auto_approve_all(workflow: Workflow, run_output):
    """
    自动批准所有暂停的 HITL 步骤（用于非交互模式）。
    """
    while run_output.is_paused:
        reviews = getattr(run_output, "steps_requiring_output_review", None) or []
        if not reviews:
            break
        for req in reviews:
            step_name = getattr(req, "step_name", "未知步骤")
            logger.info("非交互模式 - 自动确认步骤: %s", step_name)
            req.confirm()
        run_output = workflow.continue_run(run_output)
    return run_output


def run_fin_report_workflow_noninteractive(
    companies: list[dict],
    years: list[int],
    items: Optional[list[str]] = None,
) -> str:
    """
    非交互模式运行（跳过 HITL 确认）。

    适用于自动化/批处理场景。直接执行三步并返回结果。
    """
    if items is None:
        items = ["营业收入", "净利润", "总资产", "净资产", "研发费用", "经营活动现金流净额"]

    normalized_companies = []
    for c in companies:
        if isinstance(c, str):
            if ":" in c:
                name, code = c.split(":", 1)
                normalized_companies.append({"name": name.strip(), "code": normalize_code(code)})
            else:
                raise ValueError(f"公司格式错误: {c}")
        elif isinstance(c, dict):
            normalized_companies.append({
                "name": c.get("name", ""),
                "code": normalize_code(c.get("code", "")),
            })
        else:
            raise ValueError(f"不支持的公司参数类型: {type(c)}")

    input_data = json.dumps({
        "companies": normalized_companies,
        "years": [int(y) for y in years],
        "items": items,
    }, ensure_ascii=False)

    logger.info("========== 财报分析 Workflow（非交互）启动 ==========")

    run_output = fin_report_workflow.run(input_data)

    # 自动批准所有暂停的 HITL 步骤
    run_output = _auto_approve_all(fin_report_workflow, run_output)

    logger.info("========== 财报分析 Workflow（非交互）完成 ==========")
    return run_output.content or "Workflow 完成，但无最终输出。"


# ═══════════════════════════════════════════════════════════════
# __main__
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="财报下载-提取-对比分析 Workflow",
    )
    parser.add_argument("--question", "-q", help="自然语言问题（使用意图分析模式）")
    parser.add_argument("--company", action="append", help="公司，格式: 名称:代码。可重复指定")
    parser.add_argument("--companies-json", help="公司列表 JSON 文件路径")
    parser.add_argument("--years", help="报告年度，逗号分隔，如 2023,2024（仅 --company 模式需要）")
    parser.add_argument("--items", help="要提取的科目，逗号分隔，如 营业收入,净利润,研发费用")
    parser.add_argument("--noninteractive", action="store_true", help="非交互模式，跳过人工确认")
    args, _ = parser.parse_known_args()

    if args.question:
        # 自然语言问题模式
        if args.noninteractive:
            result = run_fin_report_workflow_with_question_noninteractive(args.question)
        else:
            result = run_fin_report_workflow_with_question(args.question)
    else:
        # 结构化参数模式（兼容旧用法）
        if not args.years:
            print("请通过 --years 指定报告年度，或使用 --question 模式。")
            sys.exit(1)

        companies = []
        if args.companies_json:
            data = json.loads(Path(args.companies_json).read_text(encoding="utf-8"))
            companies.extend(data)
        if args.company:
            for raw in args.company:
                if ":" not in raw:
                    raise ValueError(f"--company 需使用 名称:代码 格式，收到: {raw!r}")
                name, code = raw.split(":", 1)
                companies.append({"name": name.strip(), "code": code.strip()})
        if not companies:
            print("请通过 --company 或 --companies-json 指定公司。")
            sys.exit(1)

        years = [int(y.strip()) for y in args.years.split(",") if y.strip()]

        items = None
        if args.items:
            items = [i.strip() for i in args.items.split(",") if i.strip()]

        if args.noninteractive:
            result = run_fin_report_workflow_noninteractive(companies, years, items)
        else:
            result = run_fin_report_workflow(companies, years, items)


    print("\n" + "=" * 60)
    print("最终结果:")
    print(result[:5000] if len(result) > 5000 else result)

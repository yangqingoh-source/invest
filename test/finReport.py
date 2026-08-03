"""
测试财报下载-提取-对比分析 Workflow
====================================

用户输入自然语言问题，由 LLM 自动解析意图，然后下载→提取→分析。

测试问题示例:
  - "比较中国太保和中国平安2025年年报中权益和固收的资产配置比例"

用法:
    python test/finReport.py                  # 交互选择
    python test/finReport.py --noninteractive # 非交互自动执行
"""

import sys
from pathlib import Path

# 将项目根目录加入 sys.path
try:
    project_root = str(Path(__file__).resolve().parent.parent)
except NameError:
    project_root = Path.cwd()
sys.path.insert(0, project_root)


def extract_fin_report_by_skill(
    company_name: str,
    company_code: str,
    year: int,
    output_dir: str | None = None,
) -> dict:
    """
    下载指定公司年报 PDF，并根据技能文件提取其中需要的数据。

    流程:
      1. 下载年报 PDF（已下载则跳过）
      2. 从 PDF 提取文本
      3. 加载公司技能文件（finReportContext/{公司名}.json）
      4. 使用 LLM 按技能文件指定的章节/表格精确提取数据

    参数:
        company_name: 公司名称（如 "中国平安"）
        company_code: 股票代码（如 "601318"）
        year: 报告年度（如 2025）
        output_dir: PDF 和文本输出目录，默认使用 archive 目录

    返回:
        {
            "company": str,          # 公司名称
            "code": str,             # 股票代码
            "year": int,             # 报告年度
            "pdf_path": str,         # PDF 文件路径
            "text_path": str,        # 提取的文本缓存路径
            "text_char_count": int,  # 文本字符数
            "extraction_plan": dict, # 使用的技能提取方案
            "extracted_data": dict,  # LLM 提取的结构化数据
            "download_status": str,  # 下载状态
        }
    """
    import json
    import logging
    from src.llm.agent.finReportAnalyze_wf import (
        _download_single_company,
        load_company_skill,
        normalize_code,
        safe_name,
        _ARCHIVE_ROOT,
        _TEXT_CACHE_DIR,
    )
    from src.llm.model.common_llm import llm
    from agno.agent import Agent
    import fitz

    logger = logging.getLogger(__name__)

    code = normalize_code(company_code)

    # ── 设置输出目录 ──
    pdf_dir = output_dir or _ARCHIVE_ROOT

    # ── Step 1: 下载年报 PDF ──
    print(f"\n[1/4] 下载 {company_name}({code}) {year}年度 年报...")
    download_result = _download_single_company(
        company={"name": company_name, "code": code},
        year=year,
        output_dir=str(pdf_dir),
        overwrite=False,
    )

    pdf_path = download_result.get("本地文件路径", "")
    download_status = download_result.get("下载状态", "失败")

    if not pdf_path or not Path(pdf_path).is_file():
        msg = f"下载失败: {download_result.get('备注', '未知错误')}"
        print(f"  ✗ {msg}")
        return {
            "company": company_name,
            "code": code,
            "year": year,
            "pdf_path": "",
            "text_path": "",
            "text_char_count": 0,
            "extraction_plan": None,
            "extracted_data": None,
            "download_status": download_status,
            "error": msg,
        }

    print(f"  ✓ PDF: {pdf_path}")

    # ── Step 2: 提取 PDF 文本 ──
    import os
    os.makedirs(_TEXT_CACHE_DIR, exist_ok=True)

    safe_label = safe_name(f"{code}_{company_name}_{year}年度")
    text_path = str(Path(_TEXT_CACHE_DIR) / f"{safe_label}.txt")

    print(f"\n[2/4] 提取 PDF 文本...")
    # 检查缓存：如果缓存文件存在且长度 > PDF 大小的 50%，则使用缓存
    pdf_size = Path(pdf_path).stat().st_size if Path(pdf_path).is_file() else 0
    need_extract = True
    if Path(text_path).is_file():
        cached_size = Path(text_path).stat().st_size
        if pdf_size > 0 and cached_size > pdf_size * 0.5:
            text = Path(text_path).read_text(encoding="utf-8")
            need_extract = False
            print(f"  ✓ 使用缓存文本: {text_path} ({len(text)} 字符)")
        else:
            print(f"  ⚠ 缓存文件过短({cached_size}B) vs PDF({pdf_size}B)，重新提取...")

    if need_extract:
        doc = fitz.open(pdf_path)
        pages_text = []
        for page in doc:
            pages_text.append(page.get_text())
        doc.close()
        text = "\n\n".join(pages_text)
        # 保持全文不截断（LLM 提取阶段只发送小窗口，不受全文长度影响）
        if len(text) > 2000000:
            text = text[:2000000]
        Path(text_path).write_text(text, encoding="utf-8")
        print(f"  ✓ 文本已提取: {text_path} ({len(text)} 字符)")

    # ── Step 3: 加载技能文件 ──
    print(f"\n[3/4] 加载 {company_name} 技能文件...")
    skill = load_company_skill(company_name)

    if not skill or not skill.get("extraction_sections"):
        print(f"  ✗ 未找到 {company_name} 的技能文件，使用默认 items 方式")
        extraction_plan = None
    else:
        extraction_plan = skill
        print(f"  ✓ 已加载技能: {skill.get('description', '')}")
        print(f"    提取章节数: {len(skill['extraction_sections'])}")
        for section in skill["extraction_sections"]:
            chapter = section.get("chapter", "")
            subsection = section.get("subsection", "")
            items_count = len(section.get("items", []))
            loc = f"{chapter}"
            if subsection:
                loc += f" → {subsection}"
            print(f"    - {loc} ({items_count} 项)")

    # ── Step 4: 章节定位 → 表名定位 → LLM 提取 ──
    print(f"\n[4/4] 按技能方案定位并提取数据（LLM 模式）...")

    import re

    extracted_sections = []

    if not extraction_plan:
        print("  ⚠ 无技能方案，跳过提取")
        extracted_data = {"sections": []}
    else:
        def _find_keyword_window(full_text: str, keyword: str, window_size: int = 6000) -> str | None:
            """在全文或文本块中定位 keyword，返回附近 window_size 字符的窗口（中文字符边界精确匹配）。"""
            base_kw = re.sub(r'\([^)]*\)$', '', keyword).strip()
            pattern = re.escape(base_kw) + r'(?:\([^)]*\))?(?![\u4e00-\u9fff\u3400-\u4dbf\u2f00-\u2fdf\uf900-\ufaff])'
            m = re.search(pattern, full_text)
            if not m:
                sw_kw = re.sub(r'\s+', '', keyword)
                base_skw = re.sub(r'\([^)]*\)$', '', sw_kw).strip()
                sw_text = re.sub(r'\s+', '', full_text)
                pattern2 = re.escape(base_skw) + r'(?:\([^)]*\))?(?![\u4e00-\u9fff\u3400-\u4dbf\u2f00-\u2fdf\uf900-\ufaff])'
                m2 = re.search(pattern2, sw_text)
                if not m2:
                    return None
                orig_pos = 0
                simp_pos = 0
                for c in full_text:
                    if simp_pos >= m2.start():
                        break
                    if not c.isspace() or (simp_pos < len(sw_text) and sw_text[simp_pos] == c):
                        simp_pos += 1
                    orig_pos += 1
                idx = orig_pos
            else:
                idx = m.start()
            start = max(0, idx - window_size // 10)
            end = min(len(full_text), idx + window_size)
            return full_text[start:end]

        for sec in extraction_plan["extraction_sections"]:
            chapter = sec.get("chapter", "")
            subsection = sec.get("subsection", "")

            # ── 定位章节：先找 chapter，再找 subsection，截取区间 ──
            chapter_text = text
            chap_location = "全文"
            if chapter:
                chap_win = _find_keyword_window(text, chapter, window_size=80000)
                if chap_win:
                    chapter_text = chap_win
                    chap_location = f"章节「{chapter}」({len(chapter_text)} 字符)"
            if subsection and chapter_text:
                sub_win = _find_keyword_window(chapter_text, subsection, window_size=60000)
                if sub_win:
                    chapter_text = sub_win
                    chap_location = f"章节「{chapter}」→「{subsection}」({len(chapter_text)} 字符)"
            print(f"\n  章节定位: {chap_location}")

            for item in sec.get("items", []):
                item_name = item.get("name", "")
                sub_items = item.get("sub_items", [])
                item_type = item.get("type", "table")
                fmt = item.get("format", {"values_per_row": 2, "pick": [0, 1]})
                search_keyword = item.get("search_keyword", item_name)
                vals_per = fmt.get("values_per_row", 2)
                pick_idx = fmt.get("pick", [0, 1])

                print(f"\n  提取: {item_name} ({len(sub_items)} 项) ...")

                # ── 在章节文本内定位表名 ──
                table_number = item.get("table_number", "")
                table_window = None

                # 如果提供了 table_number，先用编号定位，再搜索关键词
                if table_number:
                    # 在 chapter_text 中找编号（如 "9.\n"）
                    tn_pattern = re.escape(table_number) + r'\s*\n'
                    tn_m = re.search(tn_pattern, chapter_text)
                    if tn_m:
                        # 在编号后 3000 字符内搜索关键词
                        after_tn = chapter_text[tn_m.end():tn_m.end() + 3000]
                        kw_m = re.search(re.escape(search_keyword), after_tn)
                        if kw_m:
                            idx_in_chapter = tn_m.end() + kw_m.start()
                            start = max(0, idx_in_chapter - 600)
                            end = min(len(chapter_text), idx_in_chapter + 12000)
                            table_window = chapter_text[start:end]
                            print(f"    ✓ 编号定位: {table_number} → {search_keyword}")

                if table_window is None:
                    table_window = _find_keyword_window(chapter_text, search_keyword, window_size=12000)
                if table_window is None:
                    table_window = _find_keyword_window(chapter_text, item_name, window_size=15000)
                if table_window is None:
                    # fallback: 全文搜索
                    table_window = _find_keyword_window(text, search_keyword, window_size=12000)
                    if table_window is None:
                        table_window = _find_keyword_window(text, item_name, window_size=15000)

                if table_window is None:
                    print(f"    ✗ 未定位到文本")
                    item_data = {
                        "name": item_name, "type": item_type, "status": "未提取到",
                        "sub_data": [{"item": si, "value_2025": "未提取到", "value_2024": "未提取到"} for si in sub_items]
                    }
                else:
                    # ── 在窗口内找下一个表格/章节边界，截断窗口避免混入相邻表格 ──
                    # 附注中的表格紧挨着（如 9./10./11. 只差几十字符），需要截断
                    window_start_offset = len(table_window) // 8  # 跳过前半部分的匹配区
                    next_boundary = re.search(r'\n\d{1,2}\.\s', table_window[window_start_offset:])
                    if next_boundary:
                        cut_pos = window_start_offset + next_boundary.start()
                        if cut_pos < len(table_window) * 0.9:  # 只有在有意义时才截断
                            table_window = table_window[:cut_pos]
                            print(f"    ✓ 定位成功 ({len(table_window)} 字符，已截断至下一边界)，正在 LLM 提取...")
                        else:
                            print(f"    ✓ 定位成功 ({len(table_window)} 字符)，正在 LLM 提取...")
                    else:
                        print(f"    ✓ 定位成功 ({len(table_window)} 字符)，正在 LLM 提取...")

                    # ── 构建 LLM prompt ──
                    sub_items_str = json.dumps(sub_items, ensure_ascii=False)
                    col_desc = f"每个科目后紧跟 {vals_per} 个数值列"
                    if vals_per == 4:
                        col_desc += "（列1=2025金额, 列2=2025占比, 列3=2024金额, 列4=2024占比）"
                        val_note = f"提取第{pick_idx[0]+1}列作为 value_2025，第{pick_idx[1]+1}列作为 value_2024（即金额列，跳过占比）"
                    elif vals_per == 3:
                        col_desc += "（列1=2025, 列2=2024, 列3=变动%）"
                        val_note = f"提取第{pick_idx[0]+1}列作为 value_2025，第{pick_idx[1]+1}列作为 value_2024"
                    else:
                        val_note = "提取前2个数值作为 value_2025 和 value_2024"

                    # 构建提示：处理多行表头、百分比科目、重复科目
                    is_rate_table = ("收益率" in item_name or "投资收益" in item_name) and vals_per == 3
                    has_duplicates = len(sub_items) != len(set(sub_items))
                    dup_warning = ""
                    if has_duplicates:
                        from collections import Counter
                        dup_counts = Counter(sub_items)
                        dup_names = [f"{k}×{v}" for k, v in dup_counts.items() if v > 1]
                        dup_warning = f"\n- **重复科目警告**：以下科目在列表中出现了多次，必须按顺序分别提取：{', '.join(dup_names)}"

                    rate_note = ""
                    if is_rate_table:
                        rate_note = '\n- **收益率科目**：名称中含「率」或「(%)」的科目（如 净投资收益率、综合投资收益率），其值是小数形式的百分比（如 3.7、6.3），不要提取成百万金额'

                    header_note = '\n- **多行表头**：如果科目名在年报中跨行显示（如「以公允价值计量且其变动计入当期损益的\\n金融资产」），请合并识别，并提取其所在行的数值'

                    prompt = f"""从以下年报文本中提取表格「{item_name}」的数据。

## 要提取的科目（{len(sub_items)} 项，必须全部返回）
{sub_items_str}

## 表格格式
{col_desc}。{val_note}。

## 年报文本（已定位到「{item_name}」附近）
{table_window}

## 重要规则
- 逐一查找每个科目录，在文本中找到对应行后提取数值
- 金额单位：人民币百万元，去掉千分位逗号（如 188,209 → 188209）
- 括号表示负数（如 (5,759) → -5759）{dup_warning}{rate_note}{header_note}
- 找不到的科目 value_2025 和 value_2024 都填 "-"
- **禁止编造数据**，只提取文本中实际存在的数值
- 返回的 JSON 数组长度必须等于 {len(sub_items)}

## 输出格式（仅返回 JSON 数组，不含 markdown 代码块标记）
[{{"item": "科目名", "value_2025": "数值", "value_2024": "数值"}}]
"""

                    temp_agent = Agent(
                        name="财报提取",
                        model=llm,
                        tools=[],
                        description="从年报文本提取表格数据",
                        instructions=prompt,
                        markdown=True,
                    )
                    resp = temp_agent.run(f"提取「{item_name}」的数据")
                    raw = (resp.content if hasattr(resp, "content") else str(resp)).strip()

                    # 解析 LLM 返回
                    if raw.startswith("```"):
                        lines = raw.split("\n")
                        if lines[0].startswith("```"): lines = lines[1:]
                        if lines and lines[-1].strip().startswith("```"): lines = lines[:-1]
                        raw = "\n".join(lines).strip()

                    try:
                        sub_data = json.loads(raw)
                        if not isinstance(sub_data, list):
                            sub_data = []
                    except json.JSONDecodeError:
                        print(f"    ⚠ LLM 返回非 JSON，原文: {raw[:200]}")
                        sub_data = []

                    # 补全缺失的科目（处理重复科目：用计数器而非集合）
                    from collections import Counter
                    expected_counts = Counter(sub_items)
                    extracted_by_name = {}
                    for d in sub_data:
                        name = d.get("item", "")
                        extracted_by_name.setdefault(name, []).append(d)

                    for si in sub_items:
                        count_expected = expected_counts[si]
                        count_extracted = len(extracted_by_name.get(si, []))
                        if count_extracted < count_expected:
                            for _ in range(count_expected - count_extracted):
                                sub_data.append({"item": si, "value_2025": "未提取到", "value_2024": "未提取到"})

                    hit_count = sum(1 for d in sub_data if d.get("value_2025", "未提取到") not in ("未提取到", "-", ""))
                    status = "成功" if hit_count == len(sub_items) else ("部分成功" if hit_count > 0 else "未提取到")
                    item_data = {"name": item_name, "type": item_type, "status": status, "sub_data": sub_data}
                    print(f"    ✓ 提取完成: {status} ({hit_count}/{len(sub_items)} 项)")

                # 组装 section
                found_sec = False
                for es in extracted_sections:
                    if es["chapter"] == chapter and es.get("subsection") == subsection:
                        es["items"].append(item_data)
                        found_sec = True
                        break
                if not found_sec:
                    extracted_sections.append({
                        "chapter": chapter,
                        "subsection": subsection if subsection else None,
                        "items": [item_data],
                    })

        extracted_data = {
            "company": company_name,
            "year": str(year),
            "sections": extracted_sections,
        }
        print(f"\n  ✓ 全部项目提取完成")

    # ── 汇总返回 ──
    result = {
        "company": company_name,
        "code": code,
        "year": year,
        "pdf_path": pdf_path,
        "text_path": text_path,
        "text_char_count": len(text),
        "extraction_plan": extraction_plan,
        "extracted_data": extracted_data,
        "download_status": download_status,
    }

    # 保存结果到文件
    output_file = Path(pdf_dir) / f"{safe_label}_extracted.json"
    output_file.write_text(json.dumps(extracted_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已保存: {output_file}")

    result["extracted_data_file"] = str(output_file)
    return result


def test_interactive():
    """
    交互模式（HITL）。

    用户输入问题，LLM 自动解析意图，然后下载→提取→分析。
    每步暂停等待: a(确认) / r(修改) / e(编辑)
    """
    from src.llm.agent.finReportAnalyze_wf import run_fin_report_workflow_with_question

    print("=" * 70)
    print("  财报分析 Workflow — 交互模式测试")
    print("=" * 70)
    print()

    default_question = (
        "请帮我比较中国太保和中国平安2025年年报中权益和固收的资产配置比例"
    )
    print(f"  默认问题: {default_question}")
    print()

    question = input("请输入问题（直接回车使用默认问题）: ").strip()
    if not question:
        question = default_question

    print(f"\n  分析问题: {question}")
    print()
    print("  4 步流程: 意图分析 → 下载年报PDF → 提取指定科目 → 对比分析")
    print("  每步暂停等待: a(确认) / r(修改) / e(编辑)")
    print()

    input("按 Enter 开始测试...")

    result = run_fin_report_workflow_with_question(question)
    print("\n" + "=" * 70)
    print("最终结果:")
    print(result[:5000] if len(result) > 5000 else result)
    return result


def test_noninteractive():
    """
    非交互模式。

    使用默认问题，自动执行全流程，无需人工确认。
    """
    from src.llm.agent.finReportAnalyze_wf import run_fin_report_workflow_with_question_noninteractive

    print("=" * 70)
    print("  财报分析 Workflow — 非交互模式测试")
    print("=" * 70)
    print()

    question = "请帮我比较中国太保和中国平安2025年年报中权益和固收的资产配置比例"

    print(f"  问题: {question}")
    print("  模式: 非交互（自动执行 4 步: 意图分析→下载→提取→分析）")
    print()

    result = run_fin_report_workflow_with_question_noninteractive(question)
    print("\n" + "=" * 70)
    print("最终结果:")
    print(result[:5000] if len(result) > 5000 else result)
    return result


def test_extract_by_skill():
    """
    测试按技能文件提取数据。

    下载指定公司年报 PDF，加载对应的技能文件，使用 LLM 按技能方案提取数据。
    """
    print("=" * 70)
    print("  按技能提取财报数据 — 测试")
    print("=" * 70)
    print()

    company_name = "中国平安"
    company_code = "601318"
    year = 2025

    print(f"  公司: {company_name} ({company_code})")
    print(f"  年度: {year}")
    print(f"  技能: finReportContext/{company_name}.json")
    print()

    result = extract_fin_report_by_skill(company_name, company_code, year)

    print("\n" + "=" * 70)
    print("提取结果摘要:")
    print("=" * 70)

    print(f"  公司: {result['company']}")
    print(f"  代码: {result['code']}")
    print(f"  年度: {result['year']}")
    print(f"  PDF: {result['pdf_path']}")
    print(f"  文本: {result['text_path']} ({result['text_char_count']} 字符)")
    print(f"  下载: {result['download_status']}")

    extraction_plan = result.get("extraction_plan")
    if extraction_plan:
        print(f"  技能: {extraction_plan.get('description', '')}")
        sections = extraction_plan.get("extraction_sections", [])
        print(f"  提取章节: {len(sections)} 个")
    else:
        print(f"  技能: 无")

    extracted_data = result.get("extracted_data")
    if isinstance(extracted_data, dict):
        sections = extracted_data.get("sections", [])
        total_items = 0
        success_items = 0
        for s in sections:
            for item in s.get("items", []):
                total_items += 1
                if item.get("status") == "成功":
                    success_items += 1
        print(f"  提取项: {success_items}/{total_items} 项成功")

    return result


def run():
    """交互选择测试模式。"""
    print("=" * 70)
    print("  财报分析 Workflow 测试运行器")
    print("=" * 70)
    print()
    print("  1. 交互模式 — 输入问题，LLM 自动解析意图，每步人工确认")
    print("  2. 非交互模式 — 使用默认问题，自动执行全流程")
    print("  3. 按技能提取 — 下载年报并按技能文件提取数据")
    print("  q. 退出")
    print()

    choice = input("请选择 [1/2/3/q]: ").strip().lower()
    if choice == "1":
        test_interactive()
    elif choice == "2":
        test_noninteractive()
    elif choice == "3":
        test_extract_by_skill()
    elif choice in ("q", "quit", "exit"):
        print("已退出。")
    else:
        print(f"无效选项: {choice}")


if __name__ == "__main__":
    result = extract_fin_report_by_skill("中国平安", "601318", 2025)
    print(f"\n提取完成！结果中包含 {len(str(result.get('extracted_data', '')))} 字符数据。")

    # ── 验证：对比 Excel 测试数据 ──
    excel_path = r"D:\code\invest\src\llm\skills\finReportContext\中国平安数据测试.xlsx"
    result_path = result.get("extracted_data_file", "")
    if result_path:
        validation_script = f"""
import json, openpyxl, re

excel_path = r'{excel_path}'
result_path = r'{result_path}'

# 读取 Excel 测试数据
wb = openpyxl.load_workbook(excel_path)
ws = wb.active
test_data = {{}}
current_table = None
for row in ws.iter_rows(min_row=1, values_only=True):
    name = str(row[0] or '').strip()
    v25 = str(row[1] or '').strip()
    v24 = str(row[2] or '').strip()
    if not name:
        continue
    if v25 == '46022' or v25 == '2025年':
        current_table = name
        test_data[current_table] = []
        continue
    if current_table:
        test_data[current_table].append({{'item': name, 'v2025': v25, 'v2024': v24}})

# 读取提取结果
with open(result_path, encoding='utf-8') as f:
    raw = json.load(f)
if 'sections' in raw:
    extracted = raw
elif 'extracted_data' in raw:
    extracted = raw['extracted_data']
else:
    raise SystemExit('无法识别结果格式')

# 构建提取索引：table_name -> [(item_name, v2025, v2024), ...]
extracted_items = {{}}
for sec in extracted.get('sections', []):
    for item in sec.get('items', []):
        ename = item.get('name', '')
        extracted_items[ename] = [(d.get('item', ''), d.get('value_2025', ''),
                                   d.get('value_2024', '')) for d in item.get('sub_data', [])]

def _fuzzy_match(si, ext_list, used_indices):
    '''模糊匹配子科目名，返回 (index, v2025, v2024) 或 None。
    先精确匹配，然后去掉括号注释匹配，最后前缀/后缀匹配。'''
    si_base = re.sub(r'\\([^)]*\\)$', '', si).strip()
    for i, (ek, ev25, ev24) in enumerate(ext_list):
        if i in used_indices:
            continue
        ek_base = re.sub(r'\\([^)]*\\)$', '', ek).strip()
        if si == ek or si_base == ek_base:
            return (i, ev25, ev24)
    # 前缀/后缀模糊
    for i, (ek, ev25, ev24) in enumerate(ext_list):
        if i in used_indices:
            continue
        ek_base = re.sub(r'\\([^)]*\\)$', '', ek).strip()
        if si_base in ek_base or ek_base in si_base:
            return (i, ev25, ev24)
    return None

print('=== 提取结果概览 ===')
for ename, items in extracted_items.items():
    ok = sum(1 for _, v25, _ in items if v25 not in ('未提取到', '-', ''))
    print(f'  [{{ename}}] {{ok}}/{{len(items)}} 项')

print()
print('=== 对比详情 ===')
total, matched, mismatched, missing = 0, 0, 0, 0
details = []
for tname, trows in test_data.items():
    # 找到匹配的提取表
    matched_ename = None
    for ename in extracted_items:
        if tname in ename or ename in tname:
            matched_ename = ename
            break
    if not matched_ename:
        details.append(f'MISS 表: {{tname}} ({{len(trows)}} 项全部缺失)')
        missing += len(trows)
        continue

    ext_list = extracted_items[matched_ename]
    used_indices = set()

    for tr in trows:
        total += 1
        ti = tr['item']
        ext = _fuzzy_match(ti, ext_list, used_indices)
        if ext is None:
            details.append(f'MISS: [{{tname}}] {{ti}} (期望={{tr["v2025"]}}/{{tr["v2024"]}})')
            missing += 1
        else:
            idx, ev25, ev24 = ext
            used_indices.add(idx)
            # 标准化数值比较
            ev25 = ev25.replace('%', '').replace('(', '-').replace(')', '').replace(',', '').strip()
            ev24 = ev24.replace('%', '').replace('(', '-').replace(')', '').replace(',', '').strip()
            tv25 = tr['v2025'].replace(',', '').replace('%', '').strip()
            tv24 = tr['v2024'].replace(',', '').replace('%', '').strip()
            try:
                ok = abs(float(ev25) - float(tv25)) < 0.05 and abs(float(ev24) - float(tv24)) < 0.05
            except ValueError:
                ok = ev25 == tv25 and ev24 == tv24
            if ok:
                matched += 1
            else:
                details.append(f'DIFF: [{{tname}}] {{ti}} -> 提取={{ev25}}/{{ev24}}  期望={{tv25}}/{{tv24}}')
                mismatched += 1

print()
print(f'Total={{total}}  匹配={{matched}}  不匹配={{mismatched}}  缺失={{missing}}')
acc = (matched / total * 100.0) if total > 0 else 0
print(f'准确率: {{acc:.1f}}%')
if details:
    print(f'\\n差异详情 ({{len(details)}} 项):')
    for d in details:
        print(f'  {{d}}')
"""
        import subprocess, tempfile, os
        uv = r"C:\Users\zola\AppData\Roaming\Python\Python312\Scripts\uv.exe"
        tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False, encoding='utf-8')
        tmp.write(validation_script)
        tmp.close()
        try:
            subprocess.run([uv, "run", "--with", "openpyxl", "python", tmp.name], cwd=os.path.dirname(__file__))
        finally:
            os.unlink(tmp.name)

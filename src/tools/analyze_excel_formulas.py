"""
Excel 底稿公式与逻辑分析工具
==============================
使用 formulas 包解析 Excel 工作簿中的公式依赖关系，
结合 openpyxl 读取标签和数值，抽取数据之间的计算逻辑。

用法:
    python src/tools/analyze_excel_formulas.py
    python src/tools/analyze_excel_formulas.py --input "data/xxx.xlsx" --output "result/formula_analysis.json"
"""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# 将项目根目录加入 sys.path
project_root = Path.cwd()
sys.path.insert(0, str(project_root))

import openpyxl
from formulas import ExcelModel


# ═══════════════════════════════════════════════════════════════
# 配置
# ═══════════════════════════════════════════════════════════════
fineName = "同业比较-新准则-2025H1-V3"
DEFAULT_INPUT = r"D:\code\invest\data\%s.xlsx"%fineName
DEFAULT_OUTPUT = r"D:\code\invest\result\formula_analysis.json"


def load_labels(workbook_path: str | Path) -> dict[str, dict[str, str]]:
    """
    用 openpyxl 读取所有 sheet 中 A 列的标签文本。
    保留前导空格用于判断缩进层级。
    返回: { sheet_name: { "A3": "投资资产(合计)", "A4": "  按投资对象分", ... } }
    """
    wb = openpyxl.load_workbook(str(workbook_path), data_only=False)
    labels: dict[str, dict[str, str]] = {}
    for sn in wb.sheetnames:
        ws = wb[sn]
        sheet_labels: dict[str, str] = {}
        for row in ws.iter_rows(min_col=1, max_col=1, values_only=False):
            cell = row[0]
            if cell.value is not None:
                sheet_labels[cell.coordinate] = str(cell.value)  # 不 strip，保留缩进空格
        labels[sn] = sheet_labels
    wb.close()
    return labels


def load_raw_values(workbook_path: str | Path) -> dict[str, dict[str, Any]]:
    """
    用 openpyxl 读取所有 cell 的原始值（公式保留为字符串，数值保留为数字）。
    返回: { sheet_name: { "B3": 2924728.08, "B4": "=ROUND(...)", ... } }
    """
    wb = openpyxl.load_workbook(str(workbook_path), data_only=False)
    values: dict[str, dict[str, Any]] = {}
    for sn in wb.sheetnames:
        ws = wb[sn]
        sheet_vals: dict[str, Any] = {}
        for row in ws.iter_rows(values_only=False):
            for cell in row:
                if cell.value is not None:
                    sheet_vals[cell.coordinate] = cell.value
        values[sn] = sheet_vals
    wb.close()
    return values


def parse_cell_ref(cell_ref: str, sheet_map: dict[str, str] | None = None) -> dict:
    """
    解析 formulas 格式的单元格引用，并标准化 sheet 名称。
    例: "'[同业比较-新准则-2025H1-V3.xlsx]SHEET1'!B3"
      → {"workbook": "...", "sheet": "Sheet1", "cell": "B3"}

    formulas 会将 sheet 名转为大写，需要用 sheet_map 映射回原始名称。
    """
    match = re.match(r"(?:\'\[(?P<wb>[^\]]+)\](?P<sheet>[^\']+)\'|(?P<sheet2>[^!]+))!(?P<cell>.+)", cell_ref)
    if match:
        raw_sheet = match.group("sheet") or match.group("sheet2")
        # 标准化 sheet 名（formulas 使用大写，映射回 openpyxl 原始名）
        if sheet_map and raw_sheet in sheet_map:
            raw_sheet = sheet_map[raw_sheet]
        return {
            "sheet": raw_sheet,
            "cell": match.group("cell"),
        }
    # 可能只有单元格引用
    return {"sheet": "", "cell": cell_ref}


def _build_sheet_map(raw_values: dict[str, dict]) -> dict[str, str]:
    """构建 formulas 大写 sheet 名 → openpyxl 原始 sheet 名的映射。"""
    mapping = {}
    for orig_name in raw_values:
        mapping[orig_name.upper().replace(" ", "")] = orig_name
    return mapping


def analyze(workbook_path: str | Path) -> dict:
    """
    加载并分析 Excel 工作簿的公式和数据逻辑。

    返回结构:
    {
        "summary": {...},
        "sheets": {
            "Sheet1": {
                "categories": [...],
                "formulas": [...],
                "cross_references": [...]
            },
            ...
        },
        "cross_sheet_map": {...},
        "dependency_chains": [...]
    }
    """
    wb_path = Path(workbook_path)
    print(f"[1/5] 读取标签和数据 ...")
    labels = load_labels(wb_path)
    raw_values = load_raw_values(wb_path)

    # 构建 sheet 名映射（formulas 使用大写）
    sheet_map = _build_sheet_map(raw_values)

    print(f"[2/5] 使用 formulas 解析依赖关系 ...")
    model = ExcelModel()
    model.load(str(wb_path))
    model.finish()
    dsp = model.dsp

    # 收集所有函数节点（公式）
    all_functions: list[dict] = []
    # sheet → cell → { formula, inputs, outputs }
    sheet_formulas: dict[str, dict[str, dict]] = defaultdict(dict)
    # 跨表引用统计
    cross_refs: list[dict] = []

    print(f"[3/5] 构建依赖图 ({len(dsp.nodes)} 个节点) ...")
    for nid, ndata in dsp.nodes.items():
        if ndata.get("type") != "function":
            continue

        func_obj = ndata.get("function")
        inputs = ndata.get("inputs", {})
        outputs = ndata.get("outputs", [])

        if not outputs:
            continue

        # 解析公式文本
        formula_text = ""
        if hasattr(func_obj, "value"):
            formula_text = str(func_obj.value) if func_obj.value else ""
        elif hasattr(func_obj, "tokens"):
            formula_text = str(func_obj) if func_obj else ""

        # 提取输出目标
        for out_ref in outputs:
            out_info = parse_cell_ref(str(out_ref), sheet_map)
            out_sheet = out_info["sheet"]
            out_cell = out_info["cell"]

            # 提取输入源
            input_refs = []
            if isinstance(inputs, dict):
                for inp_ref in inputs:
                    inp_info = parse_cell_ref(str(inp_ref), sheet_map)
                    input_refs.append(inp_info)

            # 获取输出单元格的标签
            label = labels.get(out_sheet, {}).get(out_cell, "").strip()
            # 尝试从原始值中获取公式文本（更准确）
            raw_formula = raw_values.get(out_sheet, {}).get(out_cell, "")
            if isinstance(raw_formula, str) and raw_formula.startswith("="):
                formula_text = raw_formula

            func_info = {
                "sheet": out_sheet,
                "cell": out_cell,
                "label": label,
                "formula": formula_text,
                "inputs": input_refs,
                "is_cross_sheet": any(r["sheet"] != out_sheet for r in input_refs),
            }
            all_functions.append(func_info)
            sheet_formulas[out_sheet][out_cell] = func_info

            # 收集跨表引用
            for r in input_refs:
                if r["sheet"] and r["sheet"] != out_sheet:
                    cross_refs.append({
                        "from_sheet": r["sheet"],
                        "from_cell": r["cell"],
                        "from_label": labels.get(r["sheet"], {}).get(r["cell"], "").strip(),
                        "to_sheet": out_sheet,
                        "to_cell": out_cell,
                        "to_label": label,
                        "formula": formula_text,
                    })

    print(f"[4/5] 分析公式类别 ...")
    # ── 按 Sheet 汇总 ──
    sheets_analysis: dict[str, dict] = {}
    for sn in raw_values:
        sheet_labels = labels.get(sn, {})
        sheet_vals = raw_values.get(sn, {})
        sheet_funcs = sheet_formulas.get(sn, {})

        # 收集分类（按 A 列的缩进判断层级）
        categories = _extract_categories(sheet_labels)

        # 收集公式
        formulas = list(sheet_funcs.values())

        # 统计
        total_formulas = len(formulas)
        cross_formulas = sum(1 for f in formulas if f.get("is_cross_sheet"))
        const_values = sum(
            1 for c, v in sheet_vals.items()
            if isinstance(v, (int, float)) and c not in sheet_funcs
        )

        sheets_analysis[sn] = {
            "total_cells": len(sheet_vals),
            "constant_values": const_values,
            "total_formulas": total_formulas,
            "cross_sheet_formulas": cross_formulas,
            "categories": categories,
            "formulas": formulas[:50],  # 只保留前 50 条避免过大
            "_formula_total": total_formulas,
        }

    # ── 跨表引用映射 ──
    cross_sheet_by_target: dict[str, list[dict]] = defaultdict(list)
    for cr in cross_refs:
        key = f"{cr['to_sheet']}!{cr['to_cell']}"
        cross_sheet_by_target[key].append(cr)

    # ── 依赖链分析 ──
    # 找到关键的汇总公式链（如: 投资资产 → 固收类 → 债券投资 → ...）
    dependency_chains = _find_dependency_chains(sheet_formulas, labels)

    print(f"[5/5] 输出结果 ...")

    return {
        "workbook": str(wb_path.name),
        "summary": {
            "total_sheets": len(raw_values),
            "sheet_names": list(raw_values.keys()),
            "total_formulas": len(all_functions),
            "total_cross_refs": len(cross_refs),
            "total_cells_with_values": sum(len(v) for v in raw_values.values()),
        },
        "sheets": sheets_analysis,
        "cross_sheet_map": {k: v[:10] for k, v in cross_sheet_by_target.items()},
        "cross_sheet_summary": {
            "total": len(cross_refs),
            "by_source": _group_cross_refs(cross_refs),
        },
        "dependency_chains": dependency_chains[:20],
    }


def _extract_categories(labels: dict[str, str]) -> list[dict]:
    """
    从 A 列标签中提取分类层级。
    根据缩进（空格/全角空格）判断父子关系。
    """
    categories: list[dict] = []
    level_stack: list[dict] = []

    for cell_ref in sorted(labels.keys(), key=lambda c: (int(re.sub(r"\D", "", c) or 0), c)):
        label = labels[cell_ref]
        # 计算缩进级别（空格数）
        indent = len(label) - len(label.lstrip(" 　"))
        stripped = label.strip()

        if not stripped or stripped.startswith("#"):
            continue

        level = indent // 2  # 每 2 个空格算一级
        cat = {
            "cell": cell_ref,
            "label": stripped,
            "level": level,
            "children": [],
        }

        # 找父级
        while level_stack and level_stack[-1]["level"] >= level:
            level_stack.pop()

        if level_stack:
            level_stack[-1]["children"].append(cat)
        else:
            categories.append(cat)

        level_stack.append(cat)

    return categories


def _find_dependency_chains(
    sheet_formulas: dict[str, dict[str, dict]],
    labels: dict[str, dict[str, str]],
) -> list[dict]:
    """
    找到关键的计算依赖链。
    重点关注汇总公式（如 =B5+B17+B35+B37 这类多个加数的公式）。
    """
    chains = []

    for sheet_name, funcs in sheet_formulas.items():
        for cell_ref, func_info in funcs.items():
            formula = func_info.get("formula", "")
            if not formula:
                continue

            inputs = func_info.get("inputs", [])
            label = func_info.get("label", "")

            # 只关注有多个跨行输入的汇总公式
            if len(inputs) >= 2:
                # 生成可读的描述
                input_labels = []
                for inp in inputs:
                    inp_sheet = inp.get("sheet", sheet_name)
                    inp_cell = inp.get("cell", "")
                    inp_label = labels.get(inp_sheet, {}).get(inp_cell, inp_cell).strip()
                    input_labels.append(f"{inp_sheet}!{inp_cell}({inp_label})")

                if len(input_labels) >= 2:
                    chains.append({
                        "sheet": sheet_name,
                        "cell": cell_ref,
                        "label": label,
                        "formula": formula,
                        "depends_on": input_labels,
                        "num_inputs": len(inputs),
                        "has_cross_ref": func_info.get("is_cross_sheet", False),
                    })

    # 按输入数量排序
    chains.sort(key=lambda c: c["num_inputs"], reverse=True)
    return chains


def _group_cross_refs(cross_refs: list[dict]) -> dict:
    """统计跨表引用按源 sheet 分组。"""
    groups: dict[str, int] = defaultdict(int)
    for cr in cross_refs:
        groups[cr["from_sheet"]] += 1
    return dict(sorted(groups.items(), key=lambda x: -x[1]))


def extract_metric_relations(
    workbook_path: str,
    sheet_name: str,
    label_col: str,
    data_col: str,
    prior_col: str,
    yoy_col: str,
    label_col2: str | None = None,
) -> list[dict]:
    """
    根据数据列中的公式，梳理指标之间的关联关系。

    遍历 data_col 列中所有包含公式的单元格，解析公式中的单元格引用，
    将引用映射回对应列的标签名称，输出 "指标A = 指标B + 指标C" 格式的关系。

    参数:
        workbook_path: Excel 文件路径
        sheet_name:   目标 Sheet 名称
        label_col:    标签列（如 "A"），包含各行的指标名称
        data_col:     数据列（如 "T"），包含公式（如 "=T5+T17+T35+T37"）
        prior_col:    上期列（如 "U"），引用时标注【上期】
        yoy_col:      去年同期列（如 "V"），引用时标注【去年同期】

    返回:
        [
            {
                "metric": "投资资产(合计)",
                "cell": "T3",
                "formula": "=T5+T17+T35+T37",
                "components": [
                    {"label": "一、固定收益类", "cell": "T5", "operator": "+"},
                    ...
                ],
                "relation": "投资资产(合计) = 一、固定收益类 + 二、权益投资类 + ..."
            },
            ...
        ]
    """
    wb = openpyxl.load_workbook(str(workbook_path), data_only=False)
    if sheet_name not in wb.sheetnames:
        wb.close()
        return []

    ws = wb[sheet_name]

    # ── 读取各列的标签 ──
    data_letter = data_col.upper()
    prior_letter = prior_col.upper()
    yoy_letter = yoy_col.upper()

    # 列字母 → { row: label }
    col_labels: dict[str, dict[int, str]] = {
        data_letter: {},
        prior_letter: {},
        yoy_letter: {},
    }
    col_indexes = {
        data_letter: openpyxl.utils.column_index_from_string(data_letter),
        prior_letter: openpyxl.utils.column_index_from_string(prior_letter),
        yoy_letter: openpyxl.utils.column_index_from_string(yoy_letter),
    }

    for col_let, col_idx in col_indexes.items():
        for row in ws.iter_rows(min_col=col_idx, max_col=col_idx, values_only=False):
            cell = row[0]
            if cell.value is not None:
                # 标签列用 label_col 的标签名，其他列用公式或值
                if col_let == data_letter:
                    col_labels[col_let][cell.row] = str(cell.value)
                else:
                    col_labels[col_let][cell.row] = str(cell.value)

    # 读取标签列的标签名（优先）
    row_labels: dict[int, str] = {}
    label_col_idx = openpyxl.utils.column_index_from_string(label_col.upper())
    for row in ws.iter_rows(min_col=label_col_idx, max_col=label_col_idx, values_only=False):
        cell = row[0]
        if cell.value is not None:
            row_labels[cell.row] = str(cell.value).strip()

    # 如果有第二标签列，拼接
    if label_col2:
        label_col2_idx = openpyxl.utils.column_index_from_string(label_col2.upper())
        for row in ws.iter_rows(min_col=label_col2_idx, max_col=label_col2_idx, values_only=False):
            cell = row[0]
            if cell.value is not None:
                suffix = str(cell.value).strip()
                if cell.row in row_labels:
                    row_labels[cell.row] = row_labels[cell.row] + suffix
                else:
                    row_labels[cell.row] = suffix

    # 读取数据列所有单元格的值（公式和常量）
    data_cells: dict[int, Any] = {}
    for row in ws.iter_rows(min_col=col_indexes[data_letter], max_col=col_indexes[data_letter], values_only=False):
        cell = row[0]
        if cell.value is not None:
            data_cells[cell.row] = cell.value

    wb.close()

    # ── 注解映射：列 → 后缀 ──
    col_suffix: dict[str, str] = {
        prior_letter: "【上期】",
        yoy_letter: "【去年同期】",
    }

    # ── 构建全局标签查找表：列标+行号 → (标签, 后缀) ──
    # 先用 label_col 的标签覆盖各列
    def resolve_label(col: str, r: int) -> tuple[str, str]:
        """返回 (显示标签, 后缀)。"""
        suffix = col_suffix.get(col, "")
        # 优先使用 label_col 的标签
        lbl = row_labels.get(r, "")
        if lbl:
            return lbl, suffix
        # 其次用该列自身的值（去公式前缀）
        raw = col_labels.get(col, {}).get(r, "")
        if raw.startswith("="):
            raw = raw[1:]  # 去掉 = 号
        return raw, suffix

    # ── 遍历所有有标签的行，逐行输出 ──
    relations: list[dict] = []

    for row_num in sorted(row_labels.keys()):
        metric_label = row_labels[row_num]
        data_val = data_cells.get(row_num)
        cell_ref = f"{data_letter}{row_num}"

        if data_val is None:
            relations.append({
                "metric": metric_label,
                "cell": cell_ref,
                "status": "空",
                "relation": f"{metric_label} = (空)",
                "formula": "",
                "components": [],
                "num_components": 0,
            })
        elif isinstance(data_val, str) and data_val.startswith("="):
            formula = data_val
            # 解析公式 → 替换所有单元格引用为标签
            relation_str, components, resolved_count, has_mixed_number = _resolve_formula_to_labels(
                formula, resolve_label
            )

            if resolved_count >= 1 and not has_mixed_number:
                status = "已解析"
            else:
                status = "公式（无法解析关联）"
                relation_str = f"{metric_label} = {formula}"

            relations.append({
                "metric": metric_label,
                "cell": cell_ref,
                "status": status,
                "formula": formula,
                "formula_display": f"{cell_ref}={formula.lstrip('=')}",
                "relation": f"{metric_label} = {relation_str}",
                "components": components,
                "num_components": resolved_count,
            })
        else:
            relations.append({
                "metric": metric_label,
                "cell": cell_ref,
                "status": "原始值",
                "formula": "",
                "relation": f"{metric_label} = {data_val}",
                "components": [],
                "num_components": 0,
            })

    return relations


def _expand_ranges(expr: str) -> str:
    """
    将 Excel 范围引用展开为单个单元格。
    例: "I47:I49" → "I47,I48,I49"
         "A1:C2" → "A1,A2,B1,B2,C1,C2"
    """
    range_pattern = re.compile(
        r'(?<![A-Za-z!])'
        r'([A-Za-z]{1,2})(\d+)'   # 起始 列+行
        r':'
        r'([A-Za-z]{1,2})(\d+)'   # 结束 列+行
        r'(?![A-Za-z0-9])',
    )

    def _expand(m):
        c1 = m.group(1).upper()
        r1 = int(m.group(2))
        c2 = m.group(3).upper()
        r2 = int(m.group(4))
        cells = []
        col_start = openpyxl.utils.column_index_from_string(c1)
        col_end = openpyxl.utils.column_index_from_string(c2)
        for col_num in range(col_start, col_end + 1):
            col_let = openpyxl.utils.get_column_letter(col_num)
            for row_num in range(r1, r2 + 1):
                cells.append(f"{col_let}{row_num}")
        return ",".join(cells)

    return range_pattern.sub(_expand, expr)


def _resolve_formula_to_labels(
    formula: str,
    resolve_label: callable,
) -> tuple[str, list[dict], int]:
    """
    将公式中的单元格引用替换为标签名称。

    参数:
        formula:       公式字符串（如 "=ROUND(T5+T17+T35+T37,0)"）
        resolve_label: 回调 (col_letter, row) → (label, suffix)

    返回:
        (relation_str, components, resolved_count)
        - relation_str: 替换后的可读表达式（如 "一、固定收益类 + 二、权益投资类 + ..."）
        - components: 解析出的组件列表
        - resolved_count: 成功解析为标签的引用数
    """
    inner = formula.lstrip("=").strip()

    # 去掉最外层函数包装（ROUND、IF、SUM 等），但保留内部结构
    # 逐步剥离 ROUND(...,N), IF(...,...,...), SUM(...) 等
    unwrapped = inner
    while True:
        m = re.match(r'^(\w+)\((.*)\)\s*$', unwrapped)
        if m:
            fn_name = m.group(1).upper()
            args = m.group(2)
            if fn_name in ('ROUND', 'ROUNDUP', 'ROUNDDOWN', 'INT', 'ABS'):
                # 单参数函数: ROUND(expr, N) → expr
                # 找第一个逗号（不在括号内的）
                depth = 0
                comma_pos = -1
                for i, ch in enumerate(args):
                    if ch == '(':
                        depth += 1
                    elif ch == ')':
                        depth -= 1
                    elif ch == ',' and depth == 0:
                        comma_pos = i
                        break
                if comma_pos >= 0:
                    unwrapped = args[:comma_pos].strip()
                else:
                    unwrapped = args.strip()
            elif fn_name == 'IF':
                # IF(cond, a, b) → 保留完整（复杂，不剥离）
                break
            elif fn_name == 'SUM':
                # SUM(a:b) 或 SUM(a,b,c) → 转为 + 形式
                unwrapped = args.strip()
            else:
                break
        else:
            break

    # 展开范围引用（如 I47:I49 → I47,I48,I49）
    unwrapped = _expand_ranges(unwrapped)

    # 检查: 公式中是否存在独立数字与单元格引用的加减运算（如 126984+T34）
    # 纯乘法/除法（如 T34*2）不算，两个单元格之间加减（如 T45-T46）也不算
    _MIXED_NUMBER_RE = re.compile(
        r'(?<![A-Za-z0-9])\d+\s*[\+\-]\s*[A-Za-z!]'   # 独立数字 +- 字母开头
        r'|'
        r'[A-Za-z]{1,2}\d+\s*[\+\-]\s*(?<![A-Za-z0-9])\d+'  # 单元格 +- 独立数字
    )
    has_mixed_number = bool(_MIXED_NUMBER_RE.search(unwrapped))

    # 匹配所有单元格引用: 列标(1-2个字母) + 行号
    # 排除在字母数字标识符中的匹配（如函数名）
    cell_ref_pattern = re.compile(
        r'(?<![A-Za-z!])'          # 前面不能是字母或感叹号（!是跨表引用符）
        r'([A-Za-z]{1,2})'        # 列标 1-2 个字母
        r'(\d+)'                   # 行号
        r'(?![A-Za-z0-9])',       # 后面不能是字母数字
    )

    components = []
    resolved_count = 0

    def replace_ref(match):
        nonlocal resolved_count
        col_let = match.group(1).upper()
        row_num = int(match.group(2))
        lbl, suffix = resolve_label(col_let, row_num)

        display = lbl if lbl else match.group(0)
        if suffix:
            display = f"{display}{suffix}"

        if lbl:
            resolved_count += 1
            components.append({
                "label": lbl,
                "cell": f"{col_let}{row_num}",
                "col": col_let,
                "row": row_num,
                "suffix": suffix,
                "display": display,
            })

        # 解析成功时附带单元格引用
        if lbl:
            return f"{display}({col_let}{row_num})"
        return display

    relation_str = cell_ref_pattern.sub(replace_ref, unwrapped)

    # 如果 unwrapped 与 inner 不同，说明有函数包装，加上函数名
    if unwrapped != inner:
        # 保留原始公式的函数名上下文
        pass  # 直接使用 unwrapped 的替换结果

    return relation_str, components, resolved_count, has_mixed_number


def col_letter(col_num: int) -> str:
    """将列数字转为列字母（1→A, 26→Z, 27→AA）。"""
    return openpyxl.utils.get_column_letter(col_num)


def print_metric_relations(relations: list[dict]):
    """打印指标关联关系。"""
    if not relations:
        print("  (无关联关系)")
        return

    # 按状态分组
    parsed = [r for r in relations if r["status"] == "已解析"]
    unparsed = [r for r in relations if r["status"] == "公式（无法解析关联）"]
    raw_vals = [r for r in relations if r["status"] == "原始值"]
    empty = [r for r in relations if r["status"] == "空"]

    print(f"\n  总计: {len(relations)} 个指标")
    print(f"  已解析关联: {len(parsed)} | 无法解析: {len(unparsed)} | 原始值: {len(raw_vals)} | 空: {len(empty)}")

    if parsed:
        print(f"\n{'─'*60}")
        print(f"  【已解析关联】({len(parsed)} 条)")
        print(f"{'─'*60}")
        sorted_parsed = sorted(parsed, key=lambda r: -r["num_components"])
        for r in sorted_parsed:
            print(f"\n  [{r['cell']}] {r['relation']}")
            print(f"    公式: {r.get('formula_display', r['formula'])}")
            if r["num_components"] > 5:
                comp_details = " + ".join(
                    f"{c['label']}({c['cell']})" for c in r["components"]
                )
                print(f"    明细: {comp_details}")

    if unparsed:
        print(f"\n{'─'*60}")
        print(f"  【无法解析关联】({len(unparsed)} 条)")
        print(f"{'─'*60}")
        for r in unparsed:
            print(f"\n  [{r['cell']}] {r['metric']}")
            print(f"    公式: {r.get('formula_display', r['formula'])}")

    if raw_vals:
        print(f"\n{'─'*60}")
        print(f"  【原始值】({len(raw_vals)} 条)")
        print(f"{'─'*60}")
        for r in raw_vals[:20]:
            print(f"  [{r['cell']}] {r['relation']}")
        if len(raw_vals) > 20:
            print(f"  ... 及其他 {len(raw_vals)-20} 条")

    if empty:
        print(f"\n{'─'*60}")
        print(f"  【空值】({len(empty)} 条)")
        print(f"{'─'*60}")
        for r in empty[:20]:
            print(f"  [{r['cell']}] {r['metric']} = (空)")
        if len(empty) > 20:
            print(f"  ... 及其他 {len(empty)-20} 条")


def print_summary(result: dict):
    """打印简要分析报告。"""
    summary = result["summary"]
    print("\n" + "=" * 60)
    print(f"  工作簿: {result['workbook']}")
    print(f"  Sheet 数: {summary['total_sheets']}")
    print(f"  有值单元格: {summary['total_cells_with_values']}")
    print(f"  公式总数: {summary['total_formulas']}")
    print(f"  跨表引用: {summary['total_cross_refs']}")
    print("=" * 60)

    print("\n--- 各 Sheet 概况 ---")
    for sn, info in result["sheets"].items():
        print(f"\n  [{sn}]")
        print(f"    单元格: {info['total_cells']}")
        print(f"    常量值: {info['constant_values']}")
        total = info.get("_formula_total", info["total_formulas"])
        print(f"    公式: {total} (其中跨表: {info['cross_sheet_formulas']})")
        if info["categories"]:
            print(f"    分类层级: {len(info['categories'])} 个顶级分类")

    print("\n--- 跨表引用来源 (Top 10) ---")
    for src, count in list(result["cross_sheet_summary"]["by_source"].items())[:10]:
        print(f"  {src}: {count} 次")

    print("\n--- 关键依赖链 (Top 10) ---")
    for chain in result["dependency_chains"][:10]:
        label = chain["label"] or chain["cell"]
        print(f"  {chain['sheet']}!{chain['cell']} ({label})")
        print(f"    公式: {chain['formula']}")
        print(f"    依赖 ({chain['num_inputs']} 项):")
        for dep in chain["depends_on"][:5]:
            print(f"      → {dep}")
        if len(chain["depends_on"]) > 5:
            print(f"      ... 及其他 {len(chain['depends_on']) - 5} 项")
        print()


def build_dependency_tree(
    workbook_path: str,
    sheet_name: str,
    label_col: str = "A",
    data_col: str = "T",
    prior_col: str = "U",
    yoy_col: str = "V",
    label_col2: str | None = None,
    start_cells: list[str] | None = None,
    max_depth: int = 20,
) -> list[dict]:
    """
    对指标公式进行层层递归解析，每层展开一级依赖直到无法解析。

    从 start_cells 出发，逐层将公式中的单元格引用替换为其公式/值，
    每解析一层记录该层的表达式、公式和引用明细。

    参数:
        workbook_path: Excel 文件路径
        sheet_name:   目标 Sheet 名称
        label_col:    标签列
        data_col:     数据列
        prior_col:    上期列
        yoy_col:      去年同期列
        start_cells:  起始单元格列表，为 None 则展开全部公式单元格
        max_depth:    最大展开层数

    返回:
        [{metric, cell, layers: [{level, expression, formula_display, refs}]}, ...]
    """
    wb = openpyxl.load_workbook(str(workbook_path), data_only=False)
    if sheet_name not in wb.sheetnames:
        wb.close()
        return []

    ws = wb[sheet_name]
    data_letter = data_col.upper()
    prior_letter = prior_col.upper()
    yoy_letter = yoy_col.upper()

    col_suffix: dict[str, str] = {
        prior_letter: "【上期】",
        yoy_letter: "【去年同期】",
    }

    # ── 读取标签列 ──
    row_labels: dict[int, str] = {}
    label_col_idx = openpyxl.utils.column_index_from_string(label_col.upper())
    for row in ws.iter_rows(min_col=label_col_idx, max_col=label_col_idx, values_only=False):
        cell = row[0]
        if cell.value is not None:
            row_labels[cell.row] = str(cell.value).strip()

    # 如果有第二标签列，拼接
    if label_col2:
        label_col2_idx = openpyxl.utils.column_index_from_string(label_col2.upper())
        for row in ws.iter_rows(min_col=label_col2_idx, max_col=label_col2_idx, values_only=False):
            cell = row[0]
            if cell.value is not None:
                suffix = str(cell.value).strip()
                if cell.row in row_labels:
                    row_labels[cell.row] = row_labels[cell.row] + suffix
                else:
                    row_labels[cell.row] = suffix

    # ── 读取数据列 ──
    data_col_idx = openpyxl.utils.column_index_from_string(data_letter)
    data_cells: dict[int, Any] = {}
    for row in ws.iter_rows(min_col=data_col_idx, max_col=data_col_idx, values_only=False):
        cell = row[0]
        if cell.value is not None:
            data_cells[cell.row] = cell.value

    wb.close()

    def resolve_label(col: str, r: int) -> tuple[str, str]:
        suffix = col_suffix.get(col, "")
        lbl = row_labels.get(r, "")
        return lbl, suffix

    # ── 预计算所有单元格信息 ──
    cell_info: dict[str, dict] = {}

    def _build_cell_info(cell_ref: str) -> dict:
        if cell_ref in cell_info:
            return cell_info[cell_ref]
        m = re.match(r'^([A-Za-z]{1,2})(\d+)$', cell_ref)
        if not m:
            info = {"label": cell_ref, "cell": cell_ref, "is_leaf": True,
                    "raw_value": cell_ref, "label_expr": cell_ref,
                    "cell_expr": cell_ref, "sub_refs": [],
                    "formula_display": ""}
            cell_info[cell_ref] = info
            return info
        col = m.group(1).upper()
        row_num = int(m.group(2))
        lbl, suffix = resolve_label(col, row_num)
        display_label = f"{lbl}{suffix}" if lbl else cell_ref

        if col == data_letter and row_num in data_cells:
            val = data_cells[row_num]
            if isinstance(val, str) and str(val).startswith("="):
                formula = str(val)
                label_expr, components, _, _ = _resolve_formula_to_labels(formula, resolve_label)
                cell_expr = _expand_ranges(formula.lstrip("="))
                sub_refs = [c["cell"] for c in components]
                # 去除标签表达式中的单元格引用后缀
                clean_label = re.sub(r'\([A-Z]+\d+\)', '', label_expr)
                clean_label = re.sub(r'\s+', '', clean_label)
                info = {
                    "label": display_label, "cell": cell_ref,
                    "raw_value": formula, "formula_display": f"{cell_ref}={cell_expr}",
                    "label_expr": label_expr, "clean_label_expr": clean_label,
                    "cell_expr": cell_expr,
                    "is_leaf": len(components) == 0,
                    "sub_refs": sub_refs,
                }
            else:
                raw = str(val) if val is not None else "(空)"
                info = {
                    "label": display_label, "cell": cell_ref,
                    "raw_value": val, "formula_display": f"{cell_ref}={raw}",
                    "label_expr": raw, "clean_label_expr": raw,
                    "cell_expr": raw,
                    "is_leaf": True, "sub_refs": [],
                }
        else:
            info = {
                "label": display_label, "cell": cell_ref,
                "raw_value": None, "formula_display": "",
                "label_expr": display_label, "clean_label_expr": display_label,
                "cell_expr": cell_ref,
                "is_leaf": True, "sub_refs": [],
            }
        cell_info[cell_ref] = info
        return info

    # ── 提取表达式中的所有单元格引用 ──
    def _extract_refs(expr: str) -> list[str]:
        """从 cell_expr（如 'T5/T3'）中提取所有单元格引用。"""
        expanded = _expand_ranges(expr)
        refs = []
        for m in re.finditer(r'(?<![A-Za-z!])([A-Za-z]{1,2})(\d+)(?![A-Za-z0-9])', expanded):
            refs.append(f"{m.group(1).upper()}{m.group(2)}")
        return refs

    # ── 对单个根单元格进行层层展开 ──
    def _expand_root(root_cell: str) -> dict:
        root_info = _build_cell_info(root_cell)
        if root_info["is_leaf"]:
            return {
                "metric": root_info["label"],
                "cell": root_cell,
                "layers": [{
                    "level": 1,
                    "expression": f"{root_info['label']} = {root_info['label_expr']}",
                    "formula_display": root_info["formula_display"],
                    "refs": [],
                }],
                "total_layers": 1,
            }

        layers = []
        # 当前已展开的替换映射: cell_ref → info
        expanded: dict[str, dict] = {}

        # 当前根表达式的 cell 版本和 label 版本
        cur_cell_expr = root_info["cell_expr"]
        cur_label_expr = root_info["label_expr"]

        # 当前这一层要展示的引用（根直接引用的单元格）
        cur_refs: list[str] = root_info["sub_refs"][:]

        level = 1
        visited_cells = {root_cell}

        while level <= max_depth:
            # ── 构建本层的 refs 信息列表 ──
            refs_info: list[dict] = []
            for ref in cur_refs:
                info = _build_cell_info(ref)
                display_value = info["label_expr"] if not info["is_leaf"] else info["raw_value"]
                if isinstance(display_value, (int, float)):
                    display_value = str(display_value)
                refs_info.append({
                    "cell": ref,
                    "label": info["label"],
                    "raw_value": info.get("raw_value"),
                    "formula_display": info.get("formula_display", ""),
                    "is_leaf": info["is_leaf"],
                    "label_expr": info["label_expr"] if not info["is_leaf"] else "",
                    "cell_expr": info["cell_expr"] if not info["is_leaf"] else "",
                    "display": f"{info['label']} = {display_value}",
                })

            # ── 构建本层的表达式 ──
            # label 表达式：对已展开的 ref 替换为 (label = sub_label_expr)
            layer_label_expr = cur_label_expr
            layer_cell_expr = cur_cell_expr

            # 应用 expanded 替换（之前的层已展开的）
            for ref, exp_info in expanded.items():
                label_pattern = re.escape(f"{exp_info['label']}({ref})")
                label_replacement = f"({exp_info['label']} = {exp_info['label_expr']})"
                layer_label_expr = re.sub(
                    r'(?<![A-Za-z])' + label_pattern + r'(?![A-Za-z0-9)])',
                    lambda m: label_replacement, layer_label_expr
                )
                # cell 版本：ref → (sub_cell_expr)
                cell_replacement = f"({exp_info['cell_expr']})"
                layer_cell_expr = re.sub(
                    r'(?<![A-Za-z])' + re.escape(ref) + r'(?![A-Za-z0-9)])',
                    lambda m: cell_replacement, layer_cell_expr
                )

            # 对于本层新遇到的 leaf，也显示（但从 root 角度）
            # 构建完整的 expression 字符串
            if level == 1:
                expression = f"{root_info['label']} = {root_info.get('clean_label_expr', layer_label_expr)}"
            else:
                # level 2+: "{root_label} = {original_clean_expr} = {expanded_label_expr}"
                expression = f"{root_info['label']} = {root_info.get('clean_label_expr', root_info['label_expr'])} = {layer_label_expr}"

            formula_disp = f"{root_cell}={layer_cell_expr}"

            layers.append({
                "level": level,
                "expression": expression,
                "formula_display": formula_disp,
                "refs": refs_info,
            })

            # ── 找出本层可展开的非叶子单元格 ──
            to_expand = []
            for ref in cur_refs:
                if ref not in expanded and ref not in visited_cells:
                    info = _build_cell_info(ref)
                    if not info["is_leaf"]:
                        to_expand.append(ref)

            if not to_expand:
                break

            # ── 展开一层：将 to_expand 中每个 cell 替换为其公式 ──
            for ref in to_expand:
                info = _build_cell_info(ref)
                expanded[ref] = info
                visited_cells.add(ref)

                # 在根表达式 cur_cell_expr 中替换 ref
                cell_repl = f"({info['cell_expr']})"
                cur_cell_expr = re.sub(
                    r'(?<![A-Za-z])' + re.escape(ref) + r'(?![A-Za-z0-9)])',
                    lambda m, cr=cell_repl: cr, cur_cell_expr
                )
                # 在 label 表达式中替换
                label_pattern = re.escape(f"{info['label']}({ref})")
                label_repl = f"({info['label']} = {info['label_expr']})"
                cur_label_expr = re.sub(
                    r'(?<![A-Za-z])' + label_pattern + r'(?![A-Za-z0-9)])',
                    lambda m, lr=label_repl: lr, cur_label_expr
                )

            # ── 下一层的 refs：收集本层展开后所有根表达式中的引用 ──
            new_refs = _extract_refs(cur_cell_expr)
            # 去重 + 保持顺序
            seen = set()
            cur_refs = []
            for r in new_refs:
                if r not in seen:
                    seen.add(r)
                    cur_refs.append(r)

            level += 1

        # ── 最终的数值层：将剩余的叶子引用替换为实际数值 ──
        if layers and _extract_refs(cur_cell_expr):
            all_leaves = all(
                _build_cell_info(r)["is_leaf"]
                for r in _extract_refs(cur_cell_expr)
            )
            if all_leaves:
                val_expr = cur_cell_expr
                val_label_expr = cur_label_expr

                refs_info = []
                for ref in _extract_refs(cur_cell_expr):
                    info = _build_cell_info(ref)
                    raw = info.get("raw_value")
                    if isinstance(raw, (int, float)):
                        raw = str(raw)
                    elif raw is None:
                        raw = "(空)"
                    refs_info.append({
                        "cell": ref, "label": info["label"],
                        "raw_value": raw, "formula_display": f"{ref}={raw}",
                        "is_leaf": True, "label_expr": "", "cell_expr": "",
                        "display": f"{info['label']} = {raw}",
                    })
                    val_expr = re.sub(
                        r'(?<![A-Za-z])' + re.escape(ref) + r'(?![A-Za-z0-9])',
                        str(raw), val_expr
                    )
                    label_pattern = re.escape(f"{info['label']}({ref})")
                    val_label_expr = re.sub(
                        r'(?<![A-Za-z])' + label_pattern,
                        str(raw), val_label_expr
                    )

                level += 1
                layers.append({
                    "level": level,
                    "expression": f"{root_info['label']} = {root_info.get('clean_label_expr', root_info['label_expr'])} = {val_label_expr}",
                    "formula_display": f"{root_cell}={val_expr}",
                    "refs": refs_info,
                })

        return {
            "metric": root_info["label"],
            "cell": root_cell,
            "layers": layers,
            "total_layers": len(layers),
        }

    # ── 确定起始单元格 ──
    if start_cells:
        roots = start_cells
    else:
        roots = []
        for row_num in sorted(row_labels.keys()):
            val = data_cells.get(row_num)
            if isinstance(val, str) and str(val).startswith("="):
                roots.append(f"{data_letter}{row_num}")

    results = []
    for cell_ref in roots:
        result = _expand_root(cell_ref)
        if result:
            results.append(result)
    return results


def print_dependency_tree(results: list[dict], max_layers_per_cell: int = 5):
    """打印层层展开的依赖树。"""
    if not results:
        print("  (无依赖树)")
        return

    total_layers = sum(r["total_layers"] for r in results)
    print(f"\n  指标数: {len(results)} | 总层数: {total_layers}")

    for idx, result in enumerate(results):
        layers = result["layers"]
        n = len(layers)
        print(f"\n{'='*70}")
        print(f"  [{result['cell']}] {result['metric']}  ({n} 层展开)")
        print(f"{'='*70}")

        for layer in layers[:max_layers_per_cell]:
            lv = layer["level"]
            print(f"\n  lv{lv}:")
            print(f"    {layer['expression']}")
            print(f"    公式: {layer['formula_display']}")

            refs = layer["refs"]
            if refs:
                print(f"    引用 ({len(refs)} 项):")
                for ref in refs:
                    if ref["is_leaf"]:
                        print(f"      [{ref['cell']}] {ref['label']} = {ref['raw_value']}")
                    else:
                        print(f"      [{ref['cell']}] {ref['label']} = {ref['label_expr']}")
                        if ref.get("formula_display"):
                            print(f"            公式: {ref['formula_display']}")

        if n > max_layers_per_cell:
            print(f"\n  ... (共 {n} 层，仅显示前 {max_layers_per_cell} 层)")


# ═══════════════════════════════════════════════════════════════
# 保存到 Excel
# ═══════════════════════════════════════════════════════════════

# 匹配跨表引用: SheetName!CellRef 或 'Sheet Name'!CellRef
_CROSS_SHEET_RE = re.compile(r"([^\+\-\*/\(\),\s=<>]+![A-Za-z]{1,2}\d+)")


def _build_rich_text(text: str) -> "openpyxl.cell.rich_text.CellRichText":
    """将文本中的跨表引用（如 平安!I2）标红，返回 CellRichText。"""
    from openpyxl.cell.rich_text import TextBlock, CellRichText
    from openpyxl.cell.text import InlineFont

    default_font = InlineFont()  # 继承单元格默认字体
    red_inline = InlineFont(color="FF0000")
    parts = _CROSS_SHEET_RE.split(text)
    blocks = []
    for i, part in enumerate(parts):
        if not part:
            continue
        if i % 2 == 1:
            blocks.append(TextBlock(red_inline, part))
        else:
            blocks.append(TextBlock(default_font, part))
    return CellRichText(*blocks) if blocks else CellRichText(TextBlock(default_font, text))


def save_analysis_to_excel(
    source_path: str,
    sheet_name: str,
    label_col: str,
    relations: list[dict],
    trees: list[dict],
    output_path: str,
    sheet_prefix: str = "",
    label_col2: str | None = None,
    wb: "openpyxl.Workbook | None" = None,
):
    """
    将 extract_metric_relations 和 build_dependency_tree 结果保存到 Excel。

    三个 sheet 名称前加上 sheet_prefix（如 "平安#"）。
    若 wb 已传入则追加 sheet，否则新建工作簿。
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    # ── 读取源 Excel 的标签列 ──
    wb_src = openpyxl.load_workbook(str(source_path), data_only=False)
    ws_src = wb_src[sheet_name]
    label_col_idx = openpyxl.utils.column_index_from_string(label_col.upper())
    src_labels: dict[int, str] = {}
    for row in ws_src.iter_rows(min_col=label_col_idx, max_col=label_col_idx, values_only=False):
        cell = row[0]
        if cell.value is not None:
            src_labels[cell.row] = str(cell.value).strip()

    # 如果有第二标签列，拼接
    if label_col2:
        label_col2_idx = openpyxl.utils.column_index_from_string(label_col2.upper())
        for row in ws_src.iter_rows(min_col=label_col2_idx, max_col=label_col2_idx, values_only=False):
            cell = row[0]
            if cell.value is not None:
                suffix = str(cell.value).strip()
                if cell.row in src_labels:
                    src_labels[cell.row] = src_labels[cell.row] + suffix
                else:
                    src_labels[cell.row] = suffix
    wb_src.close()

    # ── 构建查找表 ──
    # relations: cell → dict
    rel_map: dict[str, dict] = {}
    for r in relations:
        rel_map[r["cell"]] = r

    # trees: cell → dict
    tree_map: dict[str, dict] = {}
    for t in trees:
        tree_map[t["cell"]] = t

    # ── 样式 ──
    header_font = Font(bold=True, size=11)
    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    header_fill2 = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
    wrap_align = Alignment(wrap_text=True, vertical="top")
    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )

    # ── 推断 data_col 列标 ──
    # 从 relations 的第一个 cell 推断
    data_col = "T"
    if relations:
        first_cell = relations[0]["cell"]
        m = re.match(r'^([A-Za-z]+)', first_cell)
        if m:
            data_col = m.group(1)
    data_col_idx = openpyxl.utils.column_index_from_string(data_col)

    own_wb = wb is None  # 是否自己创建的工作簿
    wb = wb if wb is not None else openpyxl.Workbook()

    pfx = f"{sheet_prefix}#" if sheet_prefix else ""

    # ═══════════════════════════════════════════════════════════
    # Sheet 1: 指标关联关系
    # ═══════════════════════════════════════════════════════════
    if wb.sheetnames and wb.sheetnames[0] == "Sheet":
        ws1 = wb.active
    else:
        ws1 = wb.create_sheet()
    ws1.title = f"{pfx}指标关联关系"
    headers1 = ["标签", "单元格", "状态", "公式", "关联关系", "引用数"]
    for ci, h in enumerate(headers1, 1):
        cell = ws1.cell(row=1, column=ci, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border

    row_idx = 2
    for row_num in sorted(src_labels.keys()):
        label = src_labels[row_num]
        cell_ref = f"{data_col}{row_num}"
        rel = rel_map.get(cell_ref, {})

        ws1.cell(row=row_idx, column=1, value=label).border = thin_border
        ws1.cell(row=row_idx, column=2, value=cell_ref).border = thin_border
        ws1.cell(row=row_idx, column=3, value=rel.get("status", "空")).border = thin_border
        fd = rel.get("formula_display", rel.get("formula", ""))
        cell4 = ws1.cell(row=row_idx, column=4, value=_build_rich_text(str(fd)))
        cell4.border = thin_border
        cell4.alignment = wrap_align
        rel_text = rel.get("relation", f"{label} = (空)")
        cell5 = ws1.cell(row=row_idx, column=5, value=_build_rich_text(str(rel_text)))
        cell5.border = thin_border
        cell5.alignment = wrap_align
        ws1.cell(row=row_idx, column=6, value=rel.get("num_components", 0)).border = thin_border

        # 按状态着色
        status = rel.get("status", "空")
        if status == "已解析":
            pass  # 默认
        elif status in ("公式（无法解析关联）",):
            ws1.cell(row=row_idx, column=3).font = Font(color="FF0000")
        elif status == "原始值":
            for c in range(1, 7):
                ws1.cell(row=row_idx, column=c).font = Font(color="808080")
            ws1.cell(row=row_idx, column=3).font = Font(color="FF0000")  # 状态列标红
        elif status == "空":
            for c in range(1, 7):
                ws1.cell(row=row_idx, column=c).font = Font(color="C0C0C0")

        row_idx += 1

    # 冻结首行
    ws1.freeze_panes = "A2"
    # 列宽
    ws1.column_dimensions["A"].width = 30
    ws1.column_dimensions["B"].width = 10
    ws1.column_dimensions["C"].width = 18
    ws1.column_dimensions["D"].width = 40
    ws1.column_dimensions["E"].width = 70
    ws1.column_dimensions["F"].width = 8

    # ═══════════════════════════════════════════════════════════
    # Sheet 2: 层层依赖树
    # ═══════════════════════════════════════════════════════════
    ws2 = wb.create_sheet(f"{pfx}层层依赖树")

    # 找最大层数
    max_lv = max((t["total_layers"] for t in trees), default=0)

    # 构建列头: 标签 | 单元格 | 总层数 | 底层指标 | 底层指标单元格 | lv1表达式 | lv1公式 | ...
    headers2 = ["标签", "单元格", "总层数", "底层指标", "底层指标单元格"]
    for lv in range(1, max_lv + 1):
        headers2.append(f"lv{lv}表达式")
        headers2.append(f"lv{lv}公式")

    for ci, h in enumerate(headers2, 1):
        cell = ws2.cell(row=1, column=ci, value=h)
        cell.font = header_font
        cell.fill = header_fill2
        cell.border = thin_border

    row_idx = 2
    for row_num in sorted(src_labels.keys()):
        label = src_labels[row_num]
        cell_ref = f"{data_col}{row_num}"
        tree = tree_map.get(cell_ref)
        rel = rel_map.get(cell_ref, {})

        ws2.cell(row=row_idx, column=1, value=label).border = thin_border
        ws2.cell(row=row_idx, column=2, value=cell_ref).border = thin_border

        if tree and tree["total_layers"] > 0:
            ws2.cell(row=row_idx, column=3, value=tree["total_layers"]).border = thin_border

            # ── 底层指标：收集最后一层中的叶子节点 ──
            leaf_metrics_parts: list[str] = []
            leaf_cells_parts: list[str] = []
            for layer in reversed(tree["layers"]):
                leaf_refs = [r for r in layer["refs"] if r["is_leaf"]]
                if leaf_refs:
                    for r in leaf_refs:
                        leaf_metrics_parts.append(r["display"])
                        leaf_cells_parts.append(r["cell"])
                if leaf_metrics_parts:
                    break  # 取最深一层有叶子节点的
            leaf_metrics = "; ".join(leaf_metrics_parts) if leaf_metrics_parts else ""
            leaf_cells = "; ".join(leaf_cells_parts) if leaf_cells_parts else ""
            ws2.cell(row=row_idx, column=4, value=leaf_metrics).border = thin_border
            ws2.cell(row=row_idx, column=4).alignment = wrap_align
            ws2.cell(row=row_idx, column=5, value=leaf_cells).border = thin_border
            ws2.cell(row=row_idx, column=5).alignment = wrap_align

            for layer in tree["layers"]:
                lv = layer["level"]
                expr_col = 6 + (lv - 1) * 2       # lv1表达式（列6开始）
                formula_col = 6 + (lv - 1) * 2 + 1  # lv1公式
                if expr_col <= len(headers2):
                    cell_expr = ws2.cell(row=row_idx, column=expr_col,
                                         value=_build_rich_text(str(layer["expression"])))
                    cell_expr.border = thin_border
                    cell_expr.alignment = wrap_align
                if formula_col <= len(headers2):
                    cell_formula = ws2.cell(row=row_idx, column=formula_col,
                                            value=_build_rich_text(str(layer["formula_display"])))
                    cell_formula.border = thin_border
                    cell_formula.alignment = wrap_align
        else:
            # 原始值/空值：放一个占位
            ws2.cell(row=row_idx, column=3, value=1).border = thin_border
            ws2.cell(row=row_idx, column=4, value="").border = thin_border
            ws2.cell(row=row_idx, column=5, value="").border = thin_border
            raw_rel = rel.get("relation", f"{label} = (空)")
            cell_raw = ws2.cell(row=row_idx, column=6, value=_build_rich_text(str(raw_rel)))
            cell_raw.border = thin_border
            cell_raw.alignment = wrap_align

        row_idx += 1

    ws2.freeze_panes = "A2"
    ws2.column_dimensions["A"].width = 30
    ws2.column_dimensions["B"].width = 10
    ws2.column_dimensions["C"].width = 8
    ws2.column_dimensions["D"].width = 50
    ws2.column_dimensions["E"].width = 30
    for lv in range(1, max_lv + 1):
        col_letter_expr = openpyxl.utils.get_column_letter(6 + (lv - 1) * 2)
        col_letter_formula = openpyxl.utils.get_column_letter(6 + (lv - 1) * 2 + 1)
        ws2.column_dimensions[col_letter_expr].width = 60
        ws2.column_dimensions[col_letter_formula].width = 50

    # ═══════════════════════════════════════════════════════════
    # Sheet 3: 底层指标汇总（去重，按列分开）
    # ═══════════════════════════════════════════════════════════
    ws3 = wb.create_sheet(f"{pfx}底层指标汇总")

    # ── 收集所有底层叶子指标（按单元格去重）──
    leaf_set: dict[str, dict] = {}  # cell → {label, value}

    for tree in trees:
        if tree["total_layers"] > 0:
            for layer in reversed(tree["layers"]):
                leaf_refs = [r for r in layer["refs"] if r["is_leaf"]]
                if leaf_refs:
                    for r in leaf_refs:
                        cell_name = r["cell"]
                        if cell_name not in leaf_set:
                            raw_val = r.get("raw_value", "")
                            if isinstance(raw_val, str) and str(raw_val).startswith("="):
                                raw_val = str(raw_val)[1:]
                            leaf_set[cell_name] = {
                                "label": r["label"],
                                "value": raw_val,
                            }
                    break

    for rel in relations:
        if rel["status"] == "原始值":
            cell_name = rel["cell"]
            if cell_name not in leaf_set:
                raw_val = ""
                relation = rel.get("relation", "")
                eq_pos = relation.rfind("=")
                if eq_pos >= 0:
                    raw_val = relation[eq_pos + 1:].strip()
                leaf_set[cell_name] = {
                    "label": rel["metric"],
                    "value": raw_val,
                }

    # ── 按列字母分组 ──
    col_groups: dict[str, dict[int, dict]] = {}  # col_letter → {row_num: {label, value, cell}}
    for cell_name, info in leaf_set.items():
        m = re.match(r'^([A-Za-z]+)(\d+)$', cell_name)
        if m:
            col_letter = m.group(1).upper()
            row_num = int(m.group(2))
            if col_letter not in col_groups:
                col_groups[col_letter] = {}
            col_groups[col_letter][row_num] = {
                "cell": cell_name,
                "label": info["label"],
                "value": info["value"],
            }

    # ── 按列字母排序写入 ──
    sorted_cols = sorted(col_groups.keys())
    # 每个列字母占 3 列: 单元格 | 标签 | 数值
    # 行1: 列标题（合并单元格效果用底色区分）

    fill_colors = ["D9E1F2", "E2EFDA", "FCE4D6", "D5D5F2", "F2E2D9", "D9F2D9"]
    col_idx = 1
    for i, col_letter in enumerate(sorted_cols):
        fill = PatternFill(start_color=fill_colors[i % len(fill_colors)],
                           end_color=fill_colors[i % len(fill_colors)], fill_type="solid")

        # 列标题行（合并显示）
        title_cell = ws3.cell(row=1, column=col_idx, value=f"{col_letter}列")
        title_cell.font = Font(bold=True, size=11, color="FFFFFF")
        title_cell.fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        title_cell.border = thin_border
        title_cell.alignment = Alignment(horizontal="center")
        ws3.merge_cells(start_row=1, start_column=col_idx, end_row=1, end_column=col_idx + 2)

        # 子表头
        sub_headers = ["单元格", "指标标签", "数值"]
        for j, sh in enumerate(sub_headers):
            c = ws3.cell(row=2, column=col_idx + j, value=sh)
            c.font = header_font
            c.fill = fill
            c.border = thin_border

        # 按行号排序写入数据
        rows = col_groups[col_letter]
        row_idx3 = 3
        for row_num in sorted(rows.keys()):
            data = rows[row_num]
            ws3.cell(row=row_idx3, column=col_idx, value=data["cell"]).border = thin_border
            ws3.cell(row=row_idx3, column=col_idx + 1, value=data["label"]).border = thin_border
            cell_val = ws3.cell(row=row_idx3, column=col_idx + 2,
                                value=_build_rich_text(str(data["value"])))
            cell_val.border = thin_border
            row_idx3 += 1

        # 列宽
        ws3.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = 10
        ws3.column_dimensions[openpyxl.utils.get_column_letter(col_idx + 1)].width = 35
        ws3.column_dimensions[openpyxl.utils.get_column_letter(col_idx + 2)].width = 20

        col_idx += 3

    ws3.freeze_panes = "A3"

    if own_wb:
        wb.save(output_path)
        wb.close()
    return wb


# ═══════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════

def main():
    import openpyxl

    input_file = str(DEFAULT_INPUT)

    print(f"分析文件: {input_file}")

    # ── 输出目录 ──
    output_dir = Path(r"D:\code\invest\result\excel_analysis")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"{fineName}_分析结果.xlsx"

    # 共用一个工作簿
    wb = openpyxl.Workbook()

    # ── 分析目标配置 ──
    targets = [
        {
            "sheet_name": "Sheet1",
            "label_col": "A",
            "label_col2": None,
            "data_col": "T",
            "prior_col": "U",
            "yoy_col": "V",
            "prefix": "Sheet1",
        },
        {
            "sheet_name": "平安",
            "label_col": "G",
            "label_col2": "H",
            "data_col": "I",
            "prior_col": "J",
            "yoy_col": "K",
            "prefix": "平安",
        },
    ]

    for t in targets:
        sn = t["sheet_name"]
        lc = t["label_col"]
        lc2 = t["label_col2"]
        dc = t["data_col"]
        pc = t["prior_col"]
        yc = t["yoy_col"]
        pfx = t["prefix"]

        # ── 指标关联关系分析 ──
        print(f"\n{'='*60}")
        label_desc = f"{lc}+{lc2}" if lc2 else lc
        print(f"  指标关联关系: {sn}, 标签列={label_desc}, 数据列={dc}")
        print(f"{'='*60}")
        relations = extract_metric_relations(
            input_file, sn, label_col=lc, data_col=dc, prior_col=pc, yoy_col=yc,
            label_col2=lc2,
        )
        print_metric_relations(relations)

        parsed = sum(1 for r in relations if r["status"] == "已解析")
        unparsed = sum(1 for r in relations if r["status"] == "公式（无法解析关联）")
        raw_vals = sum(1 for r in relations if r["status"] == "原始值")
        empty = sum(1 for r in relations if r["status"] == "空")
        print(f"\n共 {len(relations)} 个指标: 已解析={parsed}, 无法解析={unparsed}, 原始值={raw_vals}, 空={empty}")

        # ── 依赖树（对所有指标层层解析） ──
        print(f"\n\n{'='*60}")
        print(f"  递归依赖树（全部指标层层解析）")
        print(f"{'='*60}")

        trees = build_dependency_tree(
            input_file, sn,
            label_col=lc, data_col=dc, prior_col=pc, yoy_col=yc,
            label_col2=lc2, start_cells=None,
        )

        # 汇总统计
        total_nodes = sum(sum(len(l["refs"]) for l in t2["layers"]) for t2 in trees)
        layer_counts: dict[int, int] = {}
        for t2 in trees:
            n = t2["total_layers"]
            layer_counts[n] = layer_counts.get(n, 0) + 1

        print(f"\n  指标数: {len(trees)}")
        print(f"  总引用节点数: {total_nodes}")
        print(f"  层数分布:")
        for lv in sorted(layer_counts.keys()):
            print(f"    {lv} 层: {layer_counts[lv]} 个指标")

        # 打印前 5 个指标详情 + 层数最多的指标
        show_trees = trees[:5]
        if trees:
            deepest = max(trees, key=lambda x: x["total_layers"])
            if deepest not in show_trees:
                show_trees.append(deepest)

        print(f"\n  (展示 {len(show_trees)} 个示例，共 {len(trees)} 个指标)")
        print_dependency_tree(show_trees)

        # 将完整结果打印层数 ≥ 2 的指标汇总
        multi_layer = [t2 for t2 in trees if t2["total_layers"] >= 2]
        if multi_layer:
            print(f"\n  多层指标汇总 ({len(multi_layer)} 个有 2+ 层):")
            for t2 in multi_layer[:30]:
                lv1_refs = t2["layers"][0]["refs"]
                formula_refs = [r for r in lv1_refs if not r["is_leaf"]]
                print(f"    [{t2['cell']}] {t2['metric']}  ({t2['total_layers']} 层, {len(lv1_refs)} 引用, {len(formula_refs)} 含公式)")
            if len(multi_layer) > 30:
                print(f"    ... 及其他 {len(multi_layer) - 30} 个")

        # ── 追加到 Excel ──
        save_analysis_to_excel(
            input_file, sn, lc, relations, trees, str(output_file),
            sheet_prefix=pfx, label_col2=lc2, wb=wb,
        )

    # ── 最终保存 ──
    wb.save(str(output_file))
    wb.close()
    print(f"\n分析结果已保存: {output_file}")


if __name__ == "__main__":
    main()

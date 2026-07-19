"""
Paper2Spec 工具
===============
封装 x2strategy/paper2spec 的解析和提取功能为 Agent 工具函数。
"""

import os
import sys
import json
import logging
from pathlib import Path

# 将 x2strategy 加入 sys.path，使 paper2spec 模块可导入
_X2STRATEGY_DIR = Path(__file__).resolve().parent.parent.parent / "skills" / "x2strategy"
if str(_X2STRATEGY_DIR) not in sys.path:
    sys.path.insert(0, str(_X2STRATEGY_DIR))

from paper2spec.parser import parse_document
from paper2spec.extractor import extract_spec
from paper2spec.models import PaperContent, ExtractionResult
from paper2spec.render import content_to_markdown, spec_to_markdown

logger = logging.getLogger(__name__)


# 支持的文档格式扩展名
_SUPPORTED_DOC_EXTENSIONS = {".pdf", ".md", ".markdown", ".docx", ".txt"}

# 明确不是文档的数据文件扩展名（用于给出更友好的错误提示）
_DATA_FILE_EXTENSIONS = {".csv", ".xlsx", ".xls", ".json", ".parquet", ".feather", ".h5", ".hdf5"}


def parse_pdf_to_content(pdf_path: str) -> str:
    """
    解析PDF论文，提取结构化内容。

    参数:
        pdf_path: PDF文件路径

    返回:
        JSON字符串，包含 PaperContent（title, abstract, methodology,
        data_description, signal_logic, full_text）
    """
    if not os.path.isfile(pdf_path):
        return json.dumps({"error": f"文件不存在: {pdf_path}"}, ensure_ascii=False)

    ext = os.path.splitext(pdf_path)[1].lower()
    if ext in _DATA_FILE_EXTENSIONS:
        fname = os.path.basename(pdf_path)
        return json.dumps({
            "error": f"不支持解析数据文件: {fname}。{ext} 是数据文件格式，"
                     f"不是研报/论文文档。该文件应放在数据目录中供回测使用，"
                     f"不需要调用 parse_pdf_to_content 解析。"
        }, ensure_ascii=False)

    try:
        content: PaperContent = parse_document(pdf_path)
        return content.to_json()
    except Exception as e:
        logger.exception("解析PDF失败: %s", pdf_path)
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def extract_specs_from_content(content_json: str) -> str:
    """
    从 PaperContent 提取策略规格。

    参数:
        content_json: PaperContent 的 JSON 字符串

    返回:
        JSON字符串，包含 ExtractionResult（strategies数组，每个含indicators/logic/execution/风险管理）
    """
    try:
        content = PaperContent.from_json(content_json)
        result: ExtractionResult = extract_spec(content)
        return result.to_json()
    except Exception as e:
        logger.exception("提取策略规格失败")
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def content_to_text(content_json: str) -> str:
    """
    将 PaperContent JSON 转为可读 Markdown 文本（供 Agent 阅读）。

    参数:
        content_json: PaperContent 的 JSON 字符串

    返回:
        Markdown 格式文本
    """
    try:
        content = PaperContent.from_json(content_json)
        return content_to_markdown(content)
    except Exception as e:
        return f"转换失败: {e}"


def spec_to_text(spec_json: str) -> str:
    """
    将 ExtractionResult JSON 转为可读 Markdown 文本（供 Agent 阅读）。

    参数:
        spec_json: ExtractionResult 的 JSON 字符串

    返回:
        Markdown 格式文本
    """
    try:
        data = json.loads(spec_json)
        result = ExtractionResult.from_dict(data)
        return spec_to_markdown(result)
    except Exception as e:
        return f"转换失败: {e}"

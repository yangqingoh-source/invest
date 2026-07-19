"""
Spec2Code 工具
===============
封装 spec2code 的代码验证和回测执行功能为 Agent 工具函数。
"""

import os
import sys
import json
import subprocess
import tempfile
import logging
from pathlib import Path

# 将 x2strategy 加入 sys.path
_X2STRATEGY_DIR = Path(__file__).resolve().parent.parent.parent / "skills" / "x2strategy"
if str(_X2STRATEGY_DIR) not in sys.path:
    sys.path.insert(0, str(_X2STRATEGY_DIR))

from spec2code.validator import validate_code
from spec2code.models import ValidationResult
from spec2code.config import get_backtest_timeout

logger = logging.getLogger(__name__)


def validate_strategy_code(code: str) -> str:
    """
    AST语法校验 + Backtrader结构验证。

    参数:
        code: 策略代码字符串

    返回:
        JSON: {"valid": bool, "errors": [...], "warnings": [...]}
    """
    try:
        result: ValidationResult = validate_code(code)
        return json.dumps(result.to_dict(), ensure_ascii=False)
    except Exception as e:
        logger.exception("代码验证异常")
        return json.dumps({"valid": False, "errors": [str(e)], "warnings": []}, ensure_ascii=False)


def save_code_to_file(code: str, output_path: str) -> str:
    """
    将生成的策略代码写入文件。

    参数:
        code: 策略代码内容
        output_path: 输出文件路径

    返回:
        写入结果摘要
    """
    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(code)
        return json.dumps({
            "success": True,
            "path": output_path,
            "size_bytes": os.path.getsize(output_path),
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def run_backtest(strategy_path: str, timeout: int = None) -> str:
    """
    执行策略回测脚本。

    参数:
        strategy_path: 策略.py 文件路径
        timeout: 超时秒数，默认读取 SPEC2CODE_BACKTEST_TIMEOUT 或 300

    返回:
        JSON: {"status": "success"|"error", "stdout": "...", "stderr": "...",
               "execution_time_seconds": ...}
    """
    if timeout is None:
        timeout = get_backtest_timeout()

    start_time = __import__("time").time()

    try:
        # Windows 上默认编码为 GBK，但策略脚本输出 UTF-8 中文/emoji，
        # 必须指定 encoding='utf-8' 避免 UnicodeDecodeError。
        # 同时设置 PYTHONIOENCODING 确保子进程本身也输出 UTF-8。
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")

        result = subprocess.run(
            ["python", strategy_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",  # 遇到无法解码的字节用 � 替代，避免崩溃
            timeout=timeout,
            cwd=os.path.dirname(strategy_path),
            env=env,
        )

        elapsed = __import__("time").time() - start_time

        return json.dumps({
            "status": "success" if result.returncode == 0 else "error",
            "exit_code": result.returncode,
            "stdout": result.stdout[-5000:],  # 截断长输出
            "stderr": result.stderr[-2000:],
            "execution_time_seconds": round(elapsed, 2),
        }, ensure_ascii=False)

    except subprocess.TimeoutExpired:
        elapsed = __import__("time").time() - start_time
        return json.dumps({
            "status": "timeout",
            "error": f"回测超时 ({timeout}s)",
            "execution_time_seconds": round(elapsed, 2),
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"status": "error", "error": str(e)}, ensure_ascii=False)

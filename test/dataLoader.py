"""
根据表名从 SQLite 数据库加载数据，返回 DataFrame
"""
import sys
import os
from pathlib import Path

# 将项目根目录加入 sys.path，确保 src 模块可导入
try:
    project_root = str(Path(__file__).resolve().parent.parent)
except NameError:
    project_root = os.getcwd()
sys.path.insert(0, project_root)

import yaml

from src.config.common import CONFIG_PATH
from src.dataStorage.sqlite_helper import SqliteHelper


def _get_db_path() -> str:
    """从 sysConfig.yaml 读取数据库路径"""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return cfg["database"]["sqlite_path"]


def load_table(table_name: str, limit: int = None, db_path: str = None):
    """
    根据表名获取 SQLite 表数据，返回 DataFrame

    参数:
        table_name: 表名
        limit:      可选，限制返回行数
        db_path:    可选，数据库文件路径，默认从 sysConfig.yaml 读取

    返回:
        pd.DataFrame
    """
    if db_path is None:
        db_path = _get_db_path()

    with SqliteHelper(db_path) as db:
        df = db.read_table(table_name, limit=limit)
        print(f"表 '{table_name}' 加载完成，共 {len(df)} 行")
        return df


def list_tables(db_path: str = None):
    """
    列出 tushare.db 中所有表名及其描述

    参数:
        db_path: 可选，数据库文件路径，默认从 sysConfig.yaml 读取

    返回:
        pd.DataFrame，包含 table_name 和 description 两列
    """
    if db_path is None:
        db_path = _get_db_path()

    # 尝试导入表定义，获取表描述
    try:
        from src.dataStorage.table_definitions import TABLE_DEFINITIONS
    except ImportError:
        TABLE_DEFINITIONS = {}

    with SqliteHelper(db_path) as db:
        tables = db.list_tables()
        rows = []
        for t in tables:
            if t in TABLE_DEFINITIONS:
                cols = TABLE_DEFINITIONS[t].columns
                desc = f"{len(cols)} 列, PK: {', '.join(TABLE_DEFINITIONS[t].primary_keys)}"
            else:
                desc = f"{len(db.table_info(t))} 列"
            rows.append({"table_name": t, "description": desc})

    import pandas as pd
    result = pd.DataFrame(rows)
    print(f"数据库共 {len(result)} 张表:\n{result.to_string(index=False)}")
    return result


if __name__ == "__main__":
    # 列出所有表
    list_tables()
    fxBasicDF = load_table('fx_basic')
    fxDailyDF = load_table('fx_daily')

    stockBasicDF = load_table('stock_basic')
    



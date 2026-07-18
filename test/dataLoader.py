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

from src.dataStorage.sqlite_helper import SqliteHelper


def load_table(db_path: str, table_name: str, limit: int = None):
    """
    根据表名获取 SQLite 表数据，返回 DataFrame

    参数:
        db_path:    SQLite 数据库文件路径
        table_name: 表名
        limit:      可选，限制返回行数

    返回:
        pd.DataFrame
    """
    with SqliteHelper(db_path) as db:
        df = db.read_table(table_name, limit=limit)
        print(f"表 '{table_name}' 加载完成，共 {len(df)} 行")
        return df


if __name__ == "__main__":
    # 示例用法
    DB_PATH = "D:/code/sharedData/tushare.db"
    TABLE_NAME = "daily"

    df = load_table(DB_PATH, TABLE_NAME, limit=10)
    print(df)

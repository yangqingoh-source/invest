"""
SQLite 数据存储工具
===================
封装 SQLite 常见操作：建库、建表、写入 DataFrame、查询、关闭连接。

用法：
    from sqlite_helper import SqliteHelper

    db = SqliteHelper("D:/data/tushare.db")
    db.save_dataframe(df, "daily", if_exists="replace")
    df = db.query("SELECT * FROM daily LIMIT 10")
    db.close()
"""

import os
import sqlite3
import pandas as pd


class SqliteHelper:
    """
    SQLite 数据库操作工具

    支持上下文管理器（with 语句），自动关闭连接。
    """

    def __init__(self, db_path: str):
        """
        参数:
            db_path: SQLite 数据库文件路径，如 'D:/code/sharedData/tushare.db'
                     目录不存在时会自动创建。
        """
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")  # WAL 模式，提升并发性能

    # ---- 上下文管理器 ----

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    # ---- 表操作 ----

    def table_exists(self, table_name: str) -> bool:
        """检查表是否存在"""
        sql = "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?"
        cursor = self._conn.execute(sql, (table_name,))
        return cursor.fetchone()[0] > 0

    def list_tables(self) -> list:
        """列出数据库中所有表名"""
        sql = "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        return [row[0] for row in self._conn.execute(sql).fetchall()]

    def table_info(self, table_name: str) -> pd.DataFrame:
        """查看表结构（列名、类型等）"""
        return pd.read_sql(f"PRAGMA table_info('{table_name}')", self._conn)

    def get_row_count(self, table_name: str) -> int:
        """获取表的行数"""
        sql = f"SELECT count(*) FROM {table_name}"
        return self._conn.execute(sql).fetchone()[0]

    def create_table_from_ddl(self, ddl: str):
        """
        执行 CREATE TABLE DDL（含字段注释）

        与 pandas to_sql 不同，此方法保留 DDL 中的行内注释，
        注释会存入 sqlite_master.sql，可通过 .schema 查看。
        """
        self._conn.executescript(ddl)
        self._conn.commit()

    def table_schema(self, table_name: str) -> str:
        """查看表的建表语句（含注释）"""
        sql = "SELECT sql FROM sqlite_master WHERE type='table' AND name=?"
        row = self._conn.execute(sql, (table_name,)).fetchone()
        return row[0] if row else ""

    # ---- 同步元数据（用于增量更新追踪）----

    SYNC_LOG_DDL = """
-- sync_log: 记录每个表的同步状态
CREATE TABLE IF NOT EXISTS sync_log (
    table_name   TEXT,     -- 表名
    key_filter   TEXT,     -- 增量过滤条件（如 ts_code='000001.SZ'），'*' 表示全表
    last_value   TEXT,     -- 最后一次同步的增量列最大值（如 trade_date）
    row_count    INTEGER,  -- 最后一次同步写入行数
    sync_time    TEXT,     -- 同步时间戳
    PRIMARY KEY (table_name, key_filter)
);
"""

    def init_sync_metadata(self):
        """初始化同步元数据表（首次使用时自动调用）"""
        self.create_table_from_ddl(self.SYNC_LOG_DDL)

    def get_last_sync(self, table_name: str, key_filter: str = "*") -> dict:
        """
        获取某表最后一次同步的信息

        参数:
            table_name: 表名
            key_filter: 过滤条件标识，如 '000001.SZ'，'*' 表示全表

        返回:
            dict with keys: last_value, row_count, sync_time
            若无记录返回 None
        """
        self.init_sync_metadata()
        row = self._conn.execute(
            "SELECT last_value, row_count, sync_time FROM sync_log "
            "WHERE table_name=? AND key_filter=?",
            (table_name, key_filter)
        ).fetchone()
        if row:
            return {"last_value": row[0], "row_count": row[1], "sync_time": row[2]}
        return None

    def update_sync(self, table_name: str, key_filter: str,
                    last_value: str, row_count: int):
        """
        更新同步日志

        参数:
            table_name: 表名
            key_filter: 过滤条件标识
            last_value: 本次同步的增量列最大值
            row_count:  本次写入行数
        """
        self.init_sync_metadata()
        self._conn.execute(
            "INSERT OR REPLACE INTO sync_log "
            "(table_name, key_filter, last_value, row_count, sync_time) "
            "VALUES (?, ?, ?, ?, datetime('now', 'localtime'))",
            (table_name, key_filter, last_value, row_count)
        )
        self._conn.commit()

    # ---- 数据写入 ----

    def save_dataframe(self,
                       df: pd.DataFrame,
                       table_name: str,
                       if_exists: str = "replace",
                       primary_keys: list = None) -> int:
        """
        将 DataFrame 写入 SQLite 表

        参数:
            df:           要写入的 DataFrame
            table_name:   目标表名
            if_exists:    'replace'(替换) / 'append'(追加) / 'upsert'(按主键更新或插入)
            primary_keys: 主键列名列表，if_exists='upsert' 时必须指定

        返回:
            写入的行数
        """
        if df is None or df.empty:
            print(f"DataFrame 为空，跳过写入表 '{table_name}'")
            return 0

        if if_exists == "replace":
            # 直接替换整张表
            df.to_sql(table_name, self._conn, if_exists="replace", index=False)
            print(f"表 '{table_name}' 写入完成（replace），共 {len(df)} 行")

        elif if_exists == "append":
            # 追加数据
            df.to_sql(table_name, self._conn, if_exists="append", index=False)
            print(f"表 '{table_name}' 写入完成（append），新增 {len(df)} 行")

        elif if_exists == "upsert":
            # 存在则更新，不存在则插入
            self._upsert(df, table_name, primary_keys)

        return len(df)

    def _upsert(self, df: pd.DataFrame, table_name: str, primary_keys: list):
        """
        按主键 upsert（存在则更新，不存在则插入）

        批量实现：临时表 → DELETE JOIN → INSERT → 删除临时表。
        避免逐行操作，大幅提升大批量数据写入性能。
        """
        if not primary_keys:
            raise ValueError("upsert 模式必须指定 primary_keys")

        temp_table = f"_{table_name}_temp"
        columns = list(df.columns)
        pk_str = ", ".join(primary_keys)

        try:
            # Step 1: 写入临时表
            df.to_sql(temp_table, self._conn, if_exists="replace", index=False)

            # Step 2: 如果目标表不存在，先创建
            if not self.table_exists(table_name):
                df.head(0).to_sql(table_name, self._conn, if_exists="replace", index=False)

            # Step 3: 批量 DELETE — 用子查询 IN 按主键删除已存在的行
            pk_cols = ", ".join(primary_keys)
            self._conn.execute(
                f"DELETE FROM {table_name} "
                f"WHERE ({pk_cols}) IN ("
                f"  SELECT {pk_cols} FROM {temp_table}"
                f")"
            )

            # Step 4: 批量 INSERT — 从临时表插入全部数据
            cols_str = ", ".join(columns)
            self._conn.execute(
                f"INSERT INTO {table_name} ({cols_str}) "
                f"SELECT {cols_str} FROM {temp_table}"
            )

            # Step 5: 删除临时表
            self._conn.execute(f"DROP TABLE IF EXISTS {temp_table}")
            self._conn.commit()

        except Exception:
            self._conn.rollback()
            # 清理临时表
            try:
                self._conn.execute(f"DROP TABLE IF EXISTS {temp_table}")
            except Exception:
                pass
            raise

        print(f"表 '{table_name}' 写入完成（upsert），共 {len(df)} 行")

    # ---- 数据查询 ----

    def query(self, sql: str, params: tuple = None) -> pd.DataFrame:
        """
        执行 SQL 查询并返回 DataFrame

        参数:
            sql:    SQL 查询语句
            params: 查询参数（用于参数化查询，防止注入）

        返回:
            查询结果 DataFrame
        """
        if params:
            return pd.read_sql(sql, self._conn, params=params)
        return pd.read_sql(sql, self._conn)

    def read_table(self, table_name: str, limit: int = None) -> pd.DataFrame:
        """读取整张表"""
        if limit:
            return pd.read_sql(f"SELECT * FROM {table_name} LIMIT {limit}", self._conn)
        return pd.read_sql(f"SELECT * FROM {table_name}", self._conn)

    # ---- 其他 ----

    def commit(self):
        """手动提交事务"""
        self._conn.commit()

    def close(self):
        """关闭数据库连接"""
        if self._conn:
            self._conn.close()
            self._conn = None

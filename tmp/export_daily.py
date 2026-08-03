"""临时脚本：导出 000300.SH 日行情到 CSV（纯标准库实现）"""
import sqlite3
import csv
import os

DB_PATH = "D:/code/invest/data/tushare.db"
OUTPUT_PATH = "D:/code/invest/data/指数日行情.csv"

os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)

conn = sqlite3.connect(DB_PATH)
conn.row_factory = sqlite3.Row
cursor = conn.execute(
    "SELECT * FROM index_daily WHERE ts_code=? ORDER BY trade_date",
    ("000300.SH",)
)
rows = cursor.fetchall()

if not rows:
    print("未查询到数据")
    conn.close()
    exit()

columns = [desc[0] for desc in cursor.description]
print(f"查询到 {len(rows)} 条记录，{len(columns)} 列")

with open(OUTPUT_PATH, "w", newline="", encoding="utf-8-sig") as f:
    writer = csv.writer(f)
    writer.writerow(columns)
    writer.writerows(rows)

print(f"已导出到 {OUTPUT_PATH}")
conn.close()

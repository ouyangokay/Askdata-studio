import json
import sys
from pathlib import Path

# 将 backend 目录加入 Python 的模块搜索路径。
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.querying.duckdb_engine import DuckDbEngine


def main():
    # cases.json 和本程序在同一个目录。
    cases_path = Path(__file__).resolve().parent / "cases.json"

    with cases_path.open("r", encoding="utf-8") as file:
        cases = json.load(file)

    engine = DuckDbEngine()

    for case in cases:
        print(f"\n题目：{case['question']}")
        print(f"编号：{case['id']}")

        # 执行标准 SQL，获得当前数据下的标准答案。
        result = engine.execute(
            database="askdata_mock",
            sql=case["reference_sql"],
        )

        if not result.success:
            print(f"标准 SQL 执行失败：{result.error}")
            continue

        print("标准答案：")
        for row in result.rows:
            print(row)


if __name__ == "__main__":
    main()
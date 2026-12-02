import argparse
from datetime import date
from pathlib import Path

from app.demo_data import seed_demo_data
from app.config import BASE_DIR
from app.demo_data_lifecycle import DATA_FILES, MANIFEST_NAME, DemoDataState, inspect_dataset, reset_demo_data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="初始化或停服重置订单及净回款演示数据")
    parser.add_argument("--seed", type=int, default=20260815, help="固定随机种子")
    parser.add_argument("--reference-date", type=date.fromisoformat, help="业务参考日期 YYYY-MM-DD，默认上海当天")
    parser.add_argument("--database-dir", type=Path, help="输出 CSV 目录；未指定时沿用原演示目录")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="只读检查版本、完整性和数据契约")
    action.add_argument("--reset", action="store_true", help="显式重置七张演示 CSV；保留会话归档及其他文件")
    parser.add_argument("--server-stopped", action="store_true", help="确认已停止使用此数据目录的后端服务")
    parser.add_argument("--confirm-directory", type=Path, help="重置确认：完整的目标绝对目录")
    args = parser.parse_args()
    folder = (args.database_dir or BASE_DIR / "data" / "databases" / "askdata_mock").expanduser()
    if args.check:
        info = inspect_dataset(folder)
        print(f"{info.state.value}: {info.message}")
        raise SystemExit(0 if info.state == DemoDataState.READY else 1)
    if (args.server_stopped or args.confirm_directory) and not args.reset:
        parser.error("停服和目录确认参数只能配合 --reset 使用")
    try:
        if args.reset:
            if not args.server_stopped or args.confirm_directory is None:
                parser.error("--reset 要求 --server-stopped 和 --confirm-directory <绝对目录>")
            print(f"重置目标：{folder.resolve()}")
            print(f"覆盖文件：{', '.join(DATA_FILES)}, {MANIFEST_NAME}")
            print("保留会话归档与其余文件；服务必须已停止。")
            counts = reset_demo_data(folder, confirmed_directory=args.confirm_directory, server_stopped=args.server_stopped, seed=args.seed, reference_date=args.reference_date)
        else:
            counts = seed_demo_data(seed=args.seed, database_dir=folder, reference_date=args.reference_date)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"演示数据未就绪：{error}\n")
    print("测试数据已准备：")
    for table, count in counts.items():
        print(f"- {table}: {count} 行")

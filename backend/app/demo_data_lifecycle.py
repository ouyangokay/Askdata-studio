"""Versioned demo data, offline publishing and cross-process runtime leases."""
from __future__ import annotations

import csv
import json
import os
import stat
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Iterator

from .config import BASE_DIR, settings


MANIFEST_NAME = "demo_manifest.json"
LOCK_NAME = ".demo-data.lock"
SCHEMA_VERSION = 1
TABLE_COLUMNS = {
    "customers": {"customer_id", "customer_name", "customer_level", "region"},
    "products": {"product_id", "product_name", "category"},
    "orders_current": {"order_id", "region", "category", "order_amount", "paid_amount", "status", "order_date", "customer_id", "product_id"},
    "orders_history": {"order_id", "region", "category", "order_amount", "paid_amount", "status", "order_date", "customer_id", "product_id"},
    "sales_targets": {"target_id", "target_month", "region", "target_amount", "owner_name", "target_metric"},
    "payment_events": {"payment_id", "order_id", "paid_at", "amount_minor", "status", "region_snapshot", "customer_level_snapshot"},
    "refund_events": {"refund_id", "payment_id", "refunded_at", "amount_minor", "status"},
}
DATA_FILES = tuple(f"{name}.csv" for name in TABLE_COLUMNS)
LEGACY_FILES = frozenset(DATA_FILES[:5])


class DemoDataState(str, Enum):
    NEW = "new"
    LEGACY = "legacy"
    READY = "ready"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class DatasetInfo:
    state: DemoDataState
    message: str


class DemoDataBusyError(RuntimeError):
    pass


def _target_directory(directory: Path) -> Path:
    candidate = Path(directory).expanduser().absolute()
    # Reject aliases/junctions before resolve hides their destination.
    for component in (candidate, *candidate.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise ValueError("演示数据目录不能包含符号链接或目录联接")
    folder = candidate.resolve()
    source = BASE_DIR.resolve()
    if folder == source or folder in source.parents or folder == Path(folder.anchor):
        raise ValueError("目标必须是明确的演示数据子目录，不能是项目、backend 或磁盘根目录")
    if folder.exists() and not folder.is_dir():
        raise ValueError("演示数据目标不是目录")
    return folder


def _checked_outputs(folder: Path) -> None:
    archive = Path(settings.session_archive_file).resolve()
    for name in (*DATA_FILES, MANIFEST_NAME):
        output = folder / name
        if output.is_symlink() or output.resolve().parent != folder:
            raise ValueError(f"目标文件 {name} 不能链接到演示目录外")
        if output.exists() and not output.is_file():
            raise ValueError(f"目标 {name} 不是普通文件")
        if output.resolve() == archive:
            raise ValueError(f"目标文件 {name} 与会话归档路径冲突，不能覆盖归档")


@contextmanager
def dataset_lease(directory: Path) -> Iterator[Path]:
    """Exclusive OS lock shared by server lifespan, seed and offline reset.

    A persistent file in the canonical dataset folder gives every process the
    same lock regardless of TEMP settings. Never unlink it to release a lock:
    the OS releases a crashed process's lock itself.
    """
    folder = _target_directory(directory)
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = folder / LOCK_NAME
    if lock_path.is_symlink() or lock_path.resolve().parent != folder:
        raise ValueError("数据锁文件不能是链接")
    if lock_path.resolve() == Path(settings.session_archive_file).resolve():
        raise ValueError("数据锁文件与会话归档路径冲突")
    with lock_path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise DemoDataBusyError("演示数据正在被服务或其他生成进程使用，请先停服后重试") from error
        try:
            yield folder
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _read_tables(folder: Path) -> dict[str, list[dict[str, str]]]:
    tables = {}
    for table, required in TABLE_COLUMNS.items():
        with (folder / f"{table}.csv").open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            headers = reader.fieldnames or []
            if not required.issubset(headers) or len(headers) != len(set(headers)):
                raise ValueError(f"{table} 缺少必要字段或存在重复表头")
            rows = list(reader)
            if any(None in row or any(value is None for value in row.values()) for row in rows):
                raise ValueError(f"{table} CSV 行结构残缺")
            tables[table] = rows
    return tables


def inspect_dataset(directory: Path) -> DatasetInfo:
    """Classify and validate without creating, migrating or repairing files."""
    try:
        folder = _target_directory(directory)
        if not folder.exists():
            return DatasetInfo(DemoDataState.NEW, "全新演示目录")
        manifest = folder / MANIFEST_NAME
        csv_names = {path.name for path in folder.glob("*.csv")}
        if not manifest.exists():
            if not csv_names and not any(path.name != LOCK_NAME for path in folder.glob(".demo-*")):
                return DatasetInfo(DemoDataState.NEW, "无数据的全新演示目录")
            if LEGACY_FILES.issubset(csv_names) and not csv_names.intersection(DATA_FILES[5:]):
                return DatasetInfo(DemoDataState.LEGACY, "旧版数据缺少支付时间及退款流水；保留原文件，请停服后显式重置，不能从订单日期推断支付日期")
            return DatasetInfo(DemoDataState.INCOMPLETE, "演示数据残缺或缺少完成标记；不自动覆盖，请停服检查或显式重置")
        with manifest.open(encoding="utf-8") as stream:
            marker = json.load(stream)
        if not isinstance(marker, dict) or marker.get("dataset") != "askdata_mock" or type(marker.get("schema_version")) is not int or marker["schema_version"] != SCHEMA_VERSION:
            raise ValueError("数据版本标记不受支持")
        if marker.get("status") != "complete":
            raise ValueError("上次数据写入未完成")
        files = marker.get("files")
        if not isinstance(files, list) or len(files) != len(DATA_FILES) or set(files) != set(DATA_FILES):
            raise ValueError("完成标记中的文件集合不完整")
        # Validate current rows rather than pinning a checksum, so legitimate
        # offline corrections can be read after restarting without reset.
        from .demo_data_validation import validate_demo_data
        validate_demo_data(_read_tables(folder))
        return DatasetInfo(DemoDataState.READY, "新版演示数据完整且校验通过")
    except (OSError, ValueError, TypeError, OverflowError, csv.Error) as error:
        return DatasetInfo(DemoDataState.INCOMPLETE, f"演示数据不可用：{error}；请停服检查或显式重置")


def require_ready_dataset(directory: Path) -> None:
    info = inspect_dataset(directory)
    if info.state != DemoDataState.READY:
        raise ValueError(info.message)


def _write_marker(folder: Path, content: dict) -> None:
    temporary = folder / f".demo-manifest-{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(content, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, folder / MANIFEST_NAME)
    finally:
        temporary.unlink(missing_ok=True)


def _publish_unlocked(folder: Path, *, seed: int, reference_date: date | None) -> dict[str, int]:
    from .demo_data import _generate_demo_csvs
    from .demo_data_validation import validate_demo_data
    from .querying.dashboard_repository import BUSINESS_TIMEZONE

    _checked_outputs(folder)
    reference_date = reference_date or datetime.now(BUSINESS_TIMEZONE).date()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".demo-stage-", dir=folder) as temporary:
        stage = Path(temporary).resolve()
        # This library-owned temporary directory is the only recursive cleanup;
        # it must resolve directly under the explicitly checked target folder.
        if stage.parent != folder:
            raise ValueError("临时生成目录超出目标范围")
        counts = _generate_demo_csvs(seed=seed, database_dir=stage, reference_date=reference_date)
        validate_demo_data(_read_tables(stage))
        marker = {
            "dataset": "askdata_mock", "schema_version": SCHEMA_VERSION,
            "status": "building", "seed": seed, "reference_date": reference_date.isoformat(),
            "files": list(DATA_FILES), "generated_counts": counts,
        }
        # Stage failures preserve the previous dataset. Once commit begins,
        # any failure leaves building, never a stale successful marker.
        _checked_outputs(folder)
        _write_marker(folder, marker)
        for name in DATA_FILES:
            destination = folder / name
            if destination.resolve().parent != folder:
                raise ValueError("写入目标超出已确认目录")
            os.replace(stage / name, destination)
        _write_marker(folder, {**marker, "status": "complete"})
        return counts


def create_demo_data(directory: Path, *, seed: int = 20260815, reference_date: date | None = None) -> dict[str, int]:
    with dataset_lease(directory) as folder:
        if inspect_dataset(folder).state != DemoDataState.NEW:
            raise ValueError("目录已有数据；不会覆盖。请停服后使用 --reset 显式重置")
        return _publish_unlocked(folder, seed=seed, reference_date=reference_date)


def reset_demo_data(
    directory: Path, *, confirmed_directory: Path, server_stopped: bool,
    seed: int = 20260815, reference_date: date | None = None,
) -> dict[str, int]:
    folder = _target_directory(directory)
    confirmed = Path(confirmed_directory).expanduser()
    if not server_stopped:
        raise ValueError("重置要求先停止后端服务，并指定 --server-stopped")
    if not confirmed.is_absolute() or _target_directory(confirmed) != folder:
        raise ValueError("--confirm-directory 必须为与目标相同的已解析绝对目录")
    with dataset_lease(folder):
        return _publish_unlocked(folder, seed=seed, reference_date=reference_date)


@contextmanager
def runtime_dataset(directory: Path) -> Iterator[DatasetInfo]:
    """Keep the dataset locked for the entire ASGI server lifespan."""
    with dataset_lease(directory) as folder:
        info = inspect_dataset(folder)
        if info.state == DemoDataState.NEW:
            _publish_unlocked(folder, seed=20260815, reference_date=None)
            info = inspect_dataset(folder)
        yield info

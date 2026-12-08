"""Safe local migration from a standalone cloud-auto-save data directory."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing


EXCLUDED_CONFIG_FILES = {"credentials.json"}


@dataclass(frozen=True)
class LegacyLayout:
    root: Path
    config: Path
    database: Path | None
    config_json: Path | None
    datafiles: Path | None


def _resolved(path: str | Path) -> Path:
    value = Path(path).expanduser().resolve()
    if not value.exists():
        raise ValueError(f"迁移源目录不存在：{value.name or '目标'}")
    return value


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _has_config_markers(path: Path) -> bool:
    return (path / "sync_records.db").is_file() or (path / "quark_config.json").is_file()


def _find_layout(root: Path) -> LegacyLayout:
    candidates = []
    for candidate in (root / "config", root / "data" / "config", root):
        candidate = candidate.resolve()
        if candidate not in candidates and candidate.is_dir() and _has_config_markers(candidate):
            candidates.append(candidate)
    if not candidates:
        raise ValueError("未找到旧项目的 config、sync_records.db 或 quark_config.json")
    if len(candidates) > 1:
        # A project root with a nested config directory is common; prefer the
        # explicit config directory and reject genuinely ambiguous layouts.
        nested = [item for item in candidates if item != root and _is_within(item, root)]
        if len(nested) == 1 and all(item == root or _is_within(item, nested[0]) for item in candidates):
            config = nested[0]
        else:
            raise ValueError("找到多个可能的旧项目配置目录，请改用包含 config 的明确目录")
    else:
        config = candidates[0]
    database = config / "sync_records.db"
    config_json = config / "quark_config.json"
    datafiles = None
    for candidate in (config.parent / "datafiles", root / "datafiles", root / "data" / "datafiles"):
        candidate = candidate.resolve()
        if candidate.is_dir():
            datafiles = candidate
            break
    return LegacyLayout(
        root=root,
        config=config,
        database=database if database.is_file() else None,
        config_json=config_json if config_json.is_file() else None,
        datafiles=datafiles,
    )


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("旧项目 quark_config.json 无法读取或格式不正确") from None
    if not isinstance(value, dict):
        raise ValueError("旧项目 quark_config.json 顶层格式不正确")
    return value


def _read_sqlite(path: Path) -> tuple[int, dict | None]:
    try:
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as db, db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError("旧项目 SQLite 完整性检查未通过")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            users = 0
            if "users" in tables:
                users = db.execute("SELECT count(*) FROM users WHERE is_deleted=0").fetchone()[0]
            config = None
            if "app_config" in tables:
                row = db.execute("SELECT value FROM app_config WHERE key='quark_config'").fetchone()
                if row and isinstance(row[0], str):
                    try:
                        parsed = json.loads(row[0])
                    except json.JSONDecodeError:
                        raise ValueError("旧项目 SQLite 中的配置格式不正确") from None
                    if not isinstance(parsed, dict):
                        raise ValueError("旧项目 SQLite 中的配置格式不正确")
                    config = parsed
            return users, config
    except sqlite3.Error:
        raise ValueError("旧项目 SQLite 无法打开或完整性检查失败") from None


def _config_summary(layout: LegacyLayout) -> dict:
    json_config = _read_json(layout.config_json) if layout.config_json else None
    users, db_config = _read_sqlite(layout.database) if layout.database else (0, None)
    config = db_config or json_config or {}
    accounts = config.get("accounts", [])
    tasks = config.get("tasklist", config.get("tasks", []))
    if not isinstance(accounts, list) or not isinstance(tasks, list):
        raise ValueError("旧项目账号或任务配置格式不正确")
    if users > 1:
        raise ValueError("旧项目存在多个用户配置，请先明确选择一个用户")
    return {
        "users": users,
        "accounts": len(accounts),
        "tasks": len(tasks),
        "scheduled": isinstance(config.get("crontab"), str) and bool(config.get("crontab").strip()),
        "has_database": layout.database is not None,
        "has_config": layout.config_json is not None,
        "has_datafiles": layout.datafiles is not None,
    }


def inspect_legacy(legacy_root: str | Path, data_dir: str | Path) -> tuple[LegacyLayout, Path, dict]:
    root = _resolved(legacy_root)
    target = Path(data_dir).expanduser().resolve()
    if _is_within(target, root) or _is_within(root, target):
        raise ValueError("源目录和目标数据目录不能相同或互相包含")
    layout = _find_layout(root)
    summary = _config_summary(layout)
    if target.exists() and any(target.iterdir()):
        raise ValueError("目标数据目录已有内容，为避免覆盖请使用新的空目录")
    return layout, target, summary


def _copy_tree(source: Path, destination: Path) -> list[dict]:
    destination.mkdir(parents=True, exist_ok=True)
    copied = []
    for item in sorted(source.iterdir(), key=lambda value: value.name.casefold()):
        if item.name in EXCLUDED_CONFIG_FILES:
            continue
        target = destination / item.name
        if item.is_symlink():
            raise ValueError(f"迁移源包含不支持的符号链接：{item.name}")
        if item.is_dir():
            copied.extend(_copy_tree(item, target))
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied.append(target)
        else:
            raise ValueError(f"迁移源包含无法处理的文件：{item.name}")
    return copied


def _manifest(root: Path, files: list[Path], summary: dict) -> dict:
    entries = []
    for path in sorted(files, key=lambda value: str(value).casefold()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append({"path": str(path.relative_to(root)).replace("\\", "/"),
                        "bytes": path.stat().st_size, "sha256": digest})
    return {
        "format": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "files": entries,
    }


def _migration_report(summary: dict) -> dict:
    """Describe what the safe file migration did and what still needs review.

    The standalone engine configuration can be copied safely, but Binding's
    own works, links, follow-up records and delivery history belong to a
    different database and must never be guessed from engine task names.
    Keeping this explicit in a local report prevents a successful file copy
    from being mistaken for a complete business-data migration.
    """
    return {
        "format": 1,
        "status": "engine_files_only",
        "engine": {
            "accounts_seen": summary["accounts"],
            "tasks_seen": summary["tasks"],
            "scheduled_rule_seen": summary["scheduled"],
            "credentials_copied": False,
        },
        "binding": {
            "migrated": False,
            "reason": "旧项目只提供独立转存引擎配置，无法可靠推断 Binding 的作品、追更、分享和通知关联。",
            "next_steps": [
                "启动 Binding 后在网盘账号页核对并保存账号关联。",
                "在作品与链接页确认正式片名和自有分享链接。",
                "在作品登记中打开该作品的追更，核对已有任务。首次扫描会记录当前已存集数。",
            ],
        },
    }


def migrate_legacy(legacy_root: str | Path, data_dir: str | Path, *, apply=False,
                   backup_dir: str | Path | None = None) -> dict:
    layout, target, summary = inspect_legacy(legacy_root, data_dir)
    report = _migration_report(summary)
    result = {"status": "preview", **summary, "migration_scope": report["status"],
              "binding_migrated": report["binding"]["migrated"]}
    if not apply:
        return result
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(backup_dir).expanduser().resolve() if backup_dir else target.parent / f"{target.name}-legacy-backup-{stamp}"
    if _is_within(backup, layout.root) or _is_within(layout.root, backup):
        raise ValueError("备份目录不能位于旧项目源目录内或与其相同")
    if backup.exists():
        raise ValueError("备份目录已存在，为避免覆盖请指定新的备份目录")
    if _is_within(backup, target) or _is_within(target, backup):
        raise ValueError("备份目录不能位于目标数据目录内或包含目标数据目录")
    staging = target.parent / f".{target.name}.migration-{uuid.uuid4().hex}"
    backup_staging = backup.parent / f".{backup.name}.migration-{uuid.uuid4().hex}"
    try:
        staging.mkdir(parents=True)
        copied = _copy_tree(layout.config, staging / "engine" / "config")
        if layout.datafiles:
            copied.extend(_copy_tree(layout.datafiles, staging / "engine" / "datafiles"))
        manifest = _manifest(staging, copied, summary)
        (staging / "engine" / "migration-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (staging / "migration-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # Keep a local rollback copy of the source data, excluding Binding's
        # internal credentials. The source itself is never modified.
        backup_staging.mkdir(parents=True)
        backup_files = _copy_tree(layout.config, backup_staging / "engine" / "config")
        if layout.datafiles:
            backup_files.extend(_copy_tree(layout.datafiles, backup_staging / "engine" / "datafiles"))
        backup_manifest = _manifest(backup_staging, backup_files, summary)
        (backup_staging / "migration-manifest.json").write_text(
            json.dumps(backup_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (backup_staging / "migration-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if target.exists():
            target.rmdir()
        staging.replace(target)
        backup_staging.replace(backup)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(backup_staging, ignore_errors=True)
        raise
    return {"status": "applied", **summary, "migration_scope": report["status"],
            "binding_migrated": report["binding"]["migrated"], "backup_created": True,
            "backup_dir": str(backup), "migration_report": str(target / "migration-report.json")}

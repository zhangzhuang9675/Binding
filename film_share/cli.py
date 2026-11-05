import argparse
import hashlib
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .cas_client import CasClient, CasError
from .matching import normalize_title, resolve
from .models import Drive, Folder, TransferRequest, Work
from .store import Store
from .workflow import task_payload


def _emit(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _work(args) -> Work:
    title = args.title.strip()
    if not normalize_title(title):
        raise ValueError("作品名称不能为空")
    if args.year is not None and not 1800 <= args.year <= 2200:
        raise ValueError("年份超出有效范围")
    if args.season is not None and args.season < 1:
        raise ValueError("季数必须大于零")
    identity = json.dumps([normalize_title(title), args.year, args.season], ensure_ascii=False)
    key = "work:" + hashlib.sha256(identity.encode()).hexdigest()[:24]
    return Work(key, title, args.year, args.season)


def _read_inventory(path: str) -> list[Folder]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, list):
            raise ValueError
        result = []
        for item in data:
            if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip() for key in ("drive", "account", "folder_id", "name", "path")):
                raise ValueError
            if not item["path"].startswith("/"):
                raise ValueError
            result.append(Folder(Drive(item["drive"]), item["account"], item["folder_id"], item["name"], item["path"]))
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError("仓库清单格式不正确，需要包含 drive/account/folder_id/name/path 的数组") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="影视分享核心工具：仓库识别与转存演练")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("init-db", "初始化本地数据库"),
        ("import-inventory", "导入本地仓库清单，不扫描远程网盘"),
        ("match", "查询作品对应关系或待核实名单"),
        ("confirm-match", "记录已核实的作品与原文件夹对应关系"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--db", default="data/state.sqlite3")
        if name == "import-inventory":
            command.add_argument("--file", required=True)
        if name in {"match", "confirm-match"}:
            command.add_argument("--title", required=True)
            command.add_argument("--year", type=int)
            command.add_argument("--season", type=int)
        if name == "confirm-match":
            command.add_argument("--drive", choices=list(Drive), required=True)
            command.add_argument("--account", required=True)
            command.add_argument("--folder-id", required=True)
    probe = commands.add_parser("probe-cas", help="只读探测转存服务，不输出 Cookie 或令牌")
    probe.add_argument("--base-url", default=os.getenv("CAS_BASE_URL"))
    plan = commands.add_parser("plan-transfer", help="生成转存配置演练，不访问网盘或提交任务")
    plan.add_argument("--work-key", required=True)
    plan.add_argument("--drive", choices=list(Drive), required=True)
    plan.add_argument("--account", required=True)
    plan.add_argument("--source", required=True)
    plan.add_argument("--save-path", required=True)
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "probe-cas":
            if not args.base_url:
                raise ValueError("请设置 CAS_BASE_URL 或提供 --base-url")
            data = CasClient(args.base_url, os.getenv("CAS_TOKEN", "")).read_data()
            accounts = data.get("accounts")
            tasks = data.get("tasklist")
            if not isinstance(accounts, list) or not isinstance(tasks, list):
                raise CasError("服务返回结构与预期版本不符，需要核对后台")
            _emit({"status": "connected", "accounts": [{"name": account.get("name"), "drive_type": account.get("drive_type"), "enabled": account.get("enabled", True)} for account in accounts], "task_count": len(tasks)})
            return 0
        if args.command == "plan-transfer":
            request = TransferRequest(args.work_key, Drive(args.drive), args.account, args.source, args.save_path)
            payload = task_payload(request)
            source = urlsplit(payload["shareurl"])
            payload["shareurl"] = urlunsplit((source.scheme, source.netloc, source.path, "", ""))
            _emit({"status": "dry_run", "submitted": False, "task": payload, "note": "配置预览，未验证来源目录层级；来源查询参数和片段已隐藏"})
            return 0
        # Validate the entire import or work identity before touching storage.
        folders = _read_inventory(args.file) if args.command == "import-inventory" else None
        work = _work(args) if args.command in {"match", "confirm-match"} else None
        with Store(args.db) as store:
            if args.command == "init-db":
                _emit({"status": "initialized", "db": str(Path(args.db).resolve())})
            elif args.command == "import-inventory":
                for folder in folders:
                    store.upsert_folder(folder)
                _emit({"status": "imported", "received": len(folders), "folders_total": len(store.all_folders())})
            else:
                store.upsert_work(work)
                if args.command == "confirm-match":
                    store.confirm_link(work.key, Drive(args.drive), args.account, args.folder_id)
                match = resolve(work, store.all_folders(), store.folders_for(work.key))
                _emit({"work": asdict(work), "status": match.status, "folders": [asdict(folder) for folder in match.folders]})
        return 0
    except (ValueError, OSError, sqlite3.Error, CasError) as error:
        # HTTP errors are sanitized in CasClient; never print remote config.
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2

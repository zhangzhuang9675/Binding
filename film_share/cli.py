import argparse
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .cas_client import CasClient, CasError
from .matching import resolve
from .catalog import parse_inventory, work_from_fields
from .models import Drive, Folder, TransferRequest, Work
from .store import Store
from .workflow import task_payload


def _emit(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _positive_job_id(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("任务 ID 必须是正整数") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("任务 ID 必须是正整数")
    return parsed


def _work(args) -> Work:
    return work_from_fields(args.title, args.year, args.season)


def _read_inventory(path: str) -> list[Folder]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeError):
        raise ValueError("仓库清单不是有效 JSON 文件") from None
    return parse_inventory(data)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Binding 一体化工作台；不带参数时启动完整系统")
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
    monitor = commands.add_parser('monitor-folder', help='核对已删除任务的原目录，仅恢复监测，不创建任务')
    monitor.add_argument('--data-dir', default='data')
    monitor.add_argument('--resource-id', required=True, type=int)
    monitor.add_argument('--drive', required=True, choices=('baidu', 'quark'))
    monitor.add_argument('--apply', action='store_true', help='确认恢复监测并按已有订阅处理新增内容')
    probe = commands.add_parser("probe-cas", help="只读探测转存服务，不输出 Cookie 或令牌")
    probe.add_argument("--base-url", default=os.getenv("CAS_BASE_URL"))
    plan = commands.add_parser("plan-transfer", help="生成转存配置演练，不访问网盘或提交任务")
    plan.add_argument("--work-key", required=True)
    plan.add_argument("--title", default="", help="作品正式片名")
    plan.add_argument("--drive", choices=list(Drive), required=True)
    plan.add_argument("--account", required=True)
    plan.add_argument("--source", required=True)
    plan.add_argument("--save-path", required=True)
    migration = commands.add_parser("migrate-legacy", help="预览或迁移独立 cloud-auto-save 的本地数据")
    migration.add_argument("--legacy-root", required=True, help="旧项目数据目录或包含 config 的目录")
    migration.add_argument("--data-dir", default="data", help="Binding 目标数据目录")
    migration.add_argument("--apply", action="store_true", help="明确执行复制；默认只读预览")
    migration.add_argument("--backup-dir", help="可选的本地源数据备份目录")
    web = commands.add_parser("serve", help="外部转存服务兼容模式，须明确指定 --external-cas")
    web.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    web.add_argument("--port", type=int, default=18679)
    web.add_argument("--data-dir", default="data")
    web.add_argument("--external-cas", action="store_true", help="明确使用独立的外部转存服务，不启动内置引擎")
    sender = commands.add_parser("sender-agent", help="启动 Windows 桌面发送执行端")
    sender.add_argument("--config", help="sender.json 路径")
    sender.add_argument("--init", action="store_true", help="生成本机 sender.json 示例")
    sender.add_argument("--pair-local", action="store_true", help="保存本机配对配置，不输出令牌")
    sender.add_argument("--data-dir", help="本地 Binding 数据目录")
    sender.add_argument("--verify-job", type=_positive_job_id, help="只核验待核对 QQ 任务，不重发")
    sender.add_argument("--once", action="store_true", help="只领取一条任务")
    sender.add_argument("--job-id", type=_positive_job_id, help="只领取指定的正整数任务，并在完成后退出")
    sender.add_argument("--diagnose-qq", action="store_true", help="仅检查 QQ 控件，不发送消息")
    sender.add_argument("--diagnostic-file", default="data/sender/qq-diagnostic.json")
    sender.add_argument("--prepare-qq", action="store_true", help="重开 QQ 并启用控件读取")
    for command_name, help_text in (
        ('bundle', '启动包含转存引擎的一体化网页工作台'),
        ('start', '启动 Binding 一体化模式（bundle 的直接启动别名）'),
    ):
        bundled = commands.add_parser(command_name, help=help_text)
        bundled.add_argument('--host', choices=('127.0.0.1', '0.0.0.0'), default='127.0.0.1')
        bundled.add_argument('--port', type=int, default=18679)
        bundled.add_argument('--data-dir', default='data')
    return parser


def main(argv=None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = _parser().parse_args(arguments or ['start'])
    try:
        if args.command in ('serve', 'bundle', 'start'):
            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1–65535 之间")
            if args.command in ('bundle', 'start'):
                from .bundle import run_bundle
                return run_bundle(args.host, args.port, args.data_dir)
            internal_engine = bool(os.environ.get('BINDING_ENGINE_FILE'))
            if not internal_engine and not args.external_cas:
                print('请使用 python -m film_share start 启动完整系统。'
                      '仅连接独立外部转存服务时才使用 serve --external-cas；'
                      '该模式不提供内置网盘账号管理。', file=sys.stderr)
                return 2
            if internal_engine and args.external_cas:
                print('外部兼容模式与内置引擎环境冲突，请清除 BINDING_ENGINE_FILE 后重试。', file=sys.stderr)
                return 2
            from .web_server import serve
            serve(args.host, args.port, args.data_dir)
            return 0
        if args.command == 'monitor-folder':
            from contextlib import closing
            from .engine_proxy import EngineConnection
            from .registration_destinations import approve_folder_monitor
            from .remote_library import service_identity
            root = Path(args.data_dir)
            engine = EngineConnection(root / 'engine' / 'credentials.json')
            service = service_identity(engine.base, engine.token)
            data = CasClient(engine.base, engine.token).read_data()
            with closing(sqlite3.connect((root / 'web.sqlite3').resolve().as_uri() + '?mode=rw', uri=True)) as db:
                db.row_factory = sqlite3.Row
                approve_folder_monitor(db, service, args.resource_id, args.drive, data, apply=args.apply)
            _emit({'status': 'monitoring' if args.apply else 'eligible', 'drive': args.drive,
                   'resource_id': args.resource_id, 'task_created': False})
            return 0
        if args.command == "sender-agent":
            from .sender_agent import main as sender_main
            sender_args = []
            if args.config:
                sender_args.extend(["--config", args.config])
            if args.init:
                sender_args.append("--init")
            if args.pair_local:
                sender_args.append("--pair-local")
            if args.data_dir:
                sender_args.extend(["--data-dir",args.data_dir])
            if args.verify_job is not None:
                sender_args.extend(["--verify-job",str(args.verify_job)])
            if args.once:
                sender_args.append("--once")
            if args.job_id is not None:
                sender_args.extend(["--job-id", str(args.job_id)])
            if args.diagnose_qq:
                sender_args.extend(["--diagnose-qq", "--diagnostic-file", args.diagnostic_file])
            if args.prepare_qq:
                sender_args.extend(["--prepare-qq", "--diagnostic-file", args.diagnostic_file])
            return sender_main(sender_args)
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
            request = TransferRequest(args.work_key, Drive(args.drive), args.account, args.source, args.save_path,
                                      formal_title=args.title)
            payload = task_payload(request)
            source = urlsplit(payload["shareurl"])
            payload["shareurl"] = urlunsplit((source.scheme, source.netloc, source.path, "", ""))
            _emit({"status": "dry_run", "submitted": False, "task": payload, "note": "配置预览，未验证来源目录层级；来源查询参数和片段已隐藏"})
            return 0
        if args.command == "migrate-legacy":
            from .legacy_migration import migrate_legacy
            _emit(migrate_legacy(args.legacy_root, args.data_dir,
                                 apply=args.apply, backup_dir=args.backup_dir))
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

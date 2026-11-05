"""Web use cases; configuration and previews never send messages or submit saves."""
import os
import sqlite3
from dataclasses import asdict
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

from .cas_client import CasClient, CasError
from .catalog import parse_inventory, work_from_fields
from .matching import resolve
from .models import Drive, DriveResult
from .store import Store
from .web_store import WebStore
from .workflow import can_deliver_group_message


DEFAULTS = {
    "cas_base_url": "", "baidu_account": "", "quark_account": "",
    "baidu_save_path": "/影视", "quark_save_path": "/影视",
    "message_template": "《{title}》\n{progress}\n\n百度网盘：{baidu_url}\n夸克网盘：{quark_url}",
}
VARIABLES = {"title", "progress", "baidu_url", "quark_url"}


def validate_template(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 10000:
        raise ValueError("模板不能为空，且不能超过 10000 字")
    try:
        for _, field, spec, conversion in Formatter().parse(value):
            if field is not None and (field not in VARIABLES or spec or conversion):
                raise ValueError
    except ValueError:
        raise ValueError("模板只支持 {title}、{progress}、{baidu_url}、{quark_url} 变量") from None


class WebApp:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.web_path = self.data_dir / "web.sqlite3"
        self.core_path = str(self.data_dir / "state.sqlite3")
        with WebStore(self.web_path), Store(self.core_path):
            pass

    def credentials(self):
        with WebStore(self.web_path) as store:
            saved = store.settings()
        return (saved.get("cas_base_url", os.getenv("CAS_BASE_URL", "")),
                saved.get("cas_token", os.getenv("CAS_TOKEN", "")))

    def state(self):
        with WebStore(self.web_path) as store:
            saved = store.settings()
            settings = {key: saved.get(key, default) for key, default in DEFAULTS.items()}
            settings["cas_base_url"], token = self.credentials()
            settings["cas_token_configured"] = bool(token)
            groups = store.groups()
            activity = [dict(row) for row in store.db.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 100")]
            probe = saved.get("last_probe")
        with Store(self.core_path) as core:
            counts = {name: core.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for name, table in (("folders", "folders"), ("works", "works"), ("confirmed", "work_folders"), ("transfers", "transfers"))}
            transfers = [dict(zip(("title", "drive", "account", "save_path", "status"), row)) for row in core.db.execute(
                "SELECT w.title,t.drive,t.account,t.save_path,t.status FROM transfers t JOIN works w ON w.key=t.work_key ORDER BY t.rowid DESC LIMIT 100")]
        return {"settings": settings, "groups": groups, "counts": counts, "activity": activity,
                "transfers": transfers, "probe": probe,
                "capabilities": {"group_sending": False, "daily_selection": False, "remote_scan": False, "note_publishing": False}}

    def save_settings(self, payload):
        allowed = set(DEFAULTS) | {"cas_token", "clear_cas_token"}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise ValueError("配置字段不支持")
        values = {}
        for key, value in payload.items():
            if key == "clear_cas_token":
                if type(value) is not bool:
                    raise ValueError("清除令牌选项格式不正确")
                continue
            if not isinstance(value, str) or len(value) > 10000:
                raise ValueError("配置必须是文本，且不能超过 10000 字")
            value = value.strip()
            if key == "cas_base_url" and value:
                parsed = urlsplit(value)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                    raise ValueError("转存服务地址必须是没有账号密码、查询参数的 HTTP(S) 地址")
            if key.endswith("save_path") and (not value.startswith("/") or ".." in value.split("/")):
                raise ValueError("保存目录必须以 / 开头，不能包含上级跳转")
            if key == "message_template":
                validate_template(value)
            if key != "cas_token" or value:
                values[key] = value
        if payload.get("clear_cas_token"):
            values["cas_token"] = ""
        with WebStore(self.web_path) as store:
            if {"cas_token", "cas_base_url"} & values.keys():
                values["last_probe"] = None
            store.update(values)
            store.event("settings", "已更新后台配置")
        return {"saved": True}

    def save_group(self, payload):
        channel, identifier, name = (payload.get(key) for key in ("channel", "identifier", "name"))
        if channel not in ("qq", "xiaohongshu") or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in (identifier, name)):
            raise ValueError("请选择 QQ 群或小红书群，并填写群名称与群标识")
        enabled = payload.get("enabled", True)
        group_id = payload.get("id")
        if type(enabled) is not bool or (group_id is not None and type(group_id) is not int):
            raise ValueError("群配置格式不正确")
        with WebStore(self.web_path) as store:
            try:
                with store.db:
                    args = (channel, identifier.strip(), name.strip(), int(enabled))
                    if group_id is None:
                        group_id = store.db.execute("INSERT INTO groups(channel,identifier,name,enabled) VALUES (?,?,?,?)", args).lastrowid
                    elif store.db.execute("UPDATE groups SET channel=?,identifier=?,name=?,enabled=? WHERE id=?", (*args, group_id)).rowcount != 1:
                        raise ValueError("群目标不存在，请刷新页面")
            except sqlite3.IntegrityError:
                raise ValueError("这个渠道已经配置过同一群标识") from None
            store.event("group", "已保存群目标配置")
            return next(group for group in store.groups() if group["id"] == group_id)

    def delete_group(self, group_id):
        if type(group_id) is not int:
            raise ValueError("群标识格式不正确")
        with WebStore(self.web_path) as store:
            with store.db:
                if store.db.execute("DELETE FROM groups WHERE id=?", (group_id,)).rowcount != 1:
                    raise ValueError("群目标不存在，请刷新页面")
            store.event("group", "已删除群目标配置")
        return {"deleted": True}

    def preview(self, payload):
        values = {key: payload.get(key, "") for key in VARIABLES}
        if any(not isinstance(v, str) or len(v) > 10000 for v in values.values()) or not values["title"].strip():
            raise ValueError("请填写作品名称，预览内容不能超过 10000 字")
        results = []
        for drive in Drive:
            link = values[f"{drive.value}_url"].strip()
            values[f"{drive.value}_url"] = link
            if link:
                result = DriveResult(drive, "available", "preview-only", link)
                if not can_deliver_group_message((result,)):
                    raise ValueError("分享链接必须是对应百度或夸克网盘的 HTTPS 分享地址")
                results.append(result)
        if not results:
            raise ValueError("预览至少需要一个百度或夸克分享链接")
        with WebStore(self.web_path) as store:
            template = payload.get("template", store.settings().get("message_template", DEFAULTS["message_template"]))
        validate_template(template)
        return {"text": template.format(**values), "sent": False, "links_verified_online": False}

    def probe(self):
        base, token = self.credentials()
        client = CasClient(base, token)
        try:
            data = client.read_data()
        except CasError:
            with WebStore(self.web_path) as store:
                store.update({"last_probe": None})
                store.event("probe", "连接测试失败，请检查地址、令牌和服务状态")
            raise
        summary = {"accounts": [{"name": row.get("name"), "drive_type": row.get("drive_type"), "enabled": row.get("enabled", True)} for row in data["accounts"]], "task_count": len(data["tasklist"])}
        with WebStore(self.web_path) as store:
            store.update({"last_probe": summary})
            store.event("probe", "转存服务只读连接测试通过")
        return summary

    def inventory(self, search="", page=1):
        if type(page) is not int or page < 1 or page > 100000:
            raise ValueError("页码不正确")
        with Store(self.core_path) as store:
            pattern = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where = "WHERE name LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\'"
            total = store.db.execute("SELECT count(*) FROM folders " + where, (pattern, pattern)).fetchone()[0]
            rows = store.db.execute("SELECT drive,account,folder_id,name,path FROM folders " + where + " ORDER BY drive,account,path LIMIT 50 OFFSET ?", (pattern, pattern, (page - 1) * 50))
            return {"folders": [asdict(store._folder(row)) for row in rows], "page": page, "total": total, "page_size": 50}

    def import_inventory(self, data):
        folders = parse_inventory(data)
        with Store(self.core_path) as store:
            with store.db:
                store.db.executemany("INSERT INTO folders VALUES (?,?,?,?,?) ON CONFLICT(drive,account,folder_id) DO UPDATE SET name=excluded.name,path=excluded.path", ((f.drive.value, f.account, f.folder_id, f.name, f.path) for f in folders))
        with WebStore(self.web_path) as store:
            store.event("inventory", f"已导入 {len(folders)} 条文件夹清单")
        return {"received": len(folders)}

    def match(self, payload, confirm=False):
        work = work_from_fields(payload.get("title"), payload.get("year"), payload.get("season"))
        with Store(self.core_path) as store:
            store.upsert_work(work)
            if confirm:
                store.confirm_link(work.key, Drive(payload.get("drive")), payload.get("account"), payload.get("folder_id"))
            all_folders = store.all_folders()
            confirmed = store.folders_for(work.key)
            match = resolve(work, all_folders, confirmed)
            # Keep unconfirmed candidates visible after the first drive is linked.
            candidates = resolve(work, all_folders, ()).folders
            identity = lambda f: (f.drive, f.account, f.folder_id)
            confirmed_ids = {identity(f) for f in confirmed}
            visible = {identity(f): f for f in (*confirmed, *candidates)}
        if confirm:
            with WebStore(self.web_path) as store:
                store.event("match", "已确认作品与原文件夹对应关系")
        return {"work": asdict(work), "status": match.status,
                "folders": [{**asdict(f), "confirmed": identity(f) in confirmed_ids} for f in visible.values()]}

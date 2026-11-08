"""Local console recovery for an existing Binding installation.

There is deliberately no HTTP recovery endpoint and no password argument or
environment variable. Access to this command requires access to the data files.
"""
from __future__ import annotations

import argparse
import getpass
import json
import secrets
import sqlite3
import sys
import warnings
from contextlib import closing
from pathlib import Path

from .web_server import password_hash


def reset_admin_password(data_dir, new_password, confirmation):
    """Atomically replace the password and invalidate every prior web session.

    The directory must already contain an initialized ``web.sqlite3``. Opening
    SQLite in read/write mode prevents typos from creating a fresh installation.
    No cloud credentials, sender pairing, or application data are changed.
    """
    if not isinstance(new_password, str) or not 8 <= len(new_password) <= 200:
        raise ValueError("新密码需要 8–200 个字符")
    if new_password != confirmation:
        raise ValueError("两次输入的新密码不一致")
    if not data_dir:
        raise ValueError("必须明确指定现有 Binding 数据目录")
    path = (Path(data_dir).expanduser().resolve() / "web.sqlite3")
    if not path.is_file():
        raise ValueError("数据目录中没有现有 web.sqlite3，请核对 --data-dir")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db, db:
        # Include the audit entry in the same transaction as both auth values.
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM settings WHERE key='admin_password'").fetchone()
        if row is None:
            raise ValueError("此数据目录尚未设置管理密码，请在网页完成首次设置")
        try:
            previous = json.loads(row[0])
        except (TypeError, ValueError):
            raise ValueError("管理密码记录无效，请核对数据目录及备份") from None
        if not isinstance(previous, str) or ":" not in previous:
            raise ValueError("管理密码记录无效，请核对数据目录及备份")
        values = {
            "admin_password": password_hash(new_password),
            "admin_session_version": secrets.token_urlsafe(32),
        }
        db.executemany(
            "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ((key, json.dumps(value)) for key, value in values.items()),
        )
        db.execute("INSERT INTO activity(action,detail) VALUES (?,?)", ("auth", "已通过本地控制台重置管理密码，旧会话已失效"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="通过本地控制台重置 Binding 管理密码；需要现有数据目录的文件权限")
    parser.add_argument("--data-dir", required=True, help="现有 web.sqlite3 所在目录，必须明确指定")
    args = parser.parse_args(argv)
    try:
        # getpass otherwise falls back to echoing stdin when no terminal is
        # available. Recovery must fail safely rather than reveal the password.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            new_password = getpass.getpass("输入新的 Binding 管理密码（8–200 个字符）：")
            confirmation = getpass.getpass("再次输入新密码：")
        reset_admin_password(args.data_dir, new_password, confirmation)
    except (EOFError, KeyboardInterrupt):
        print("已取消，管理密码未修改", file=sys.stderr)
        return 130
    except getpass.GetPassWarning:
        print("无法安全隐藏密码输入，请在本机交互终端运行此命令", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print("无法更新本地管理密码，请检查数据目录、文件权限及数据库状态", file=sys.stderr)
        return 2
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({"changed": True, "sessions_invalidated": True, "message": "管理密码已重置，请使用新密码重新登录"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

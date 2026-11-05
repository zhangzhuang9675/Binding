"""Shared validation for the CLI and web catalog."""
import hashlib
import json

from .matching import normalize_title
from .models import Drive, Folder, Work


def work_from_fields(title, year=None, season=None) -> Work:
    if not isinstance(title, str) or not normalize_title(title):
        raise ValueError("作品名称不能为空")
    if year is not None and (type(year) is not int or not 1800 <= year <= 2200):
        raise ValueError("年份超出有效范围")
    if season is not None and (type(season) is not int or season < 1):
        raise ValueError("季数必须大于零")
    title = title.strip()
    identity = json.dumps([normalize_title(title), year, season], ensure_ascii=False)
    return Work("work:" + hashlib.sha256(identity.encode()).hexdigest()[:24], title, year, season)


def parse_inventory(data) -> list[Folder]:
    try:
        if not isinstance(data, list):
            raise ValueError
        result = []
        for item in data:
            fields = ("drive", "account", "folder_id", "name", "path")
            if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip() for key in fields):
                raise ValueError
            if not item["path"].startswith("/"):
                raise ValueError
            result.append(Folder(Drive(item["drive"]), item["account"], item["folder_id"], item["name"], item["path"]))
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError("仓库清单格式不正确，需要包含 drive/account/folder_id/name/path 的数组") from None

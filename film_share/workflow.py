from urllib.parse import urlsplit

from .cas_client import CasClient, CasError, UnknownOutcome
from .models import Drive, DriveResult, TransferRequest
from .store import Store


_HOSTS = {Drive.BAIDU: "pan.baidu.com", Drive.QUARK: "pan.quark.cn"}


def _valid_share(drive: Drive, url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname == _HOSTS[drive]
                and not parsed.username and not parsed.password
                and parsed.path.startswith("/s/") and bool(parsed.path[3:]))
    except ValueError:
        return False


def can_deliver_group_message(results: tuple[DriveResult, ...]) -> bool:
    """Return whether at least one verified share can be sent to group chats."""
    return any(result.status == "available" and bool(result.folder_id)
               and bool(result.share_url) and _valid_share(result.drive, result.share_url)
               for result in results)


def task_payload(request: TransferRequest) -> dict:
    if not all((request.work_key, request.account, request.save_path.strip())):
        raise ValueError("作品标识、账号和保存路径不能为空")
    if not request.save_path.startswith("/") or ".." in request.save_path.split("/"):
        raise ValueError("网盘保存路径必须是绝对路径，不能包含上级跳转")
    if not _valid_share(request.drive, request.source_url):
        raise ValueError("来源链接的网盘类型与任务不一致")
    return {
        "taskname": f"{request.work_key}:{request.drive.value}",
        "shareurl": request.source_url,
        "savepath": request.save_path,
        "account_name": request.account,
        "pattern": ".*",
        "replace": "",
        "update_subdir": ".*",
        "update_subdir_resave_mode": False,
    }


def submit_transfer(store: Store, client: CasClient | None, request: TransferRequest, dry_run: bool = True) -> str:
    payload = task_payload(request)
    if dry_run:
        return "dry_run"
    if any(folder.drive == request.drive and folder.account == request.account
           for folder in store.folders_for(request.work_key)):
        return "existing"
    previous = store.transfer_status(request)
    if previous:
        return previous
    if client is None:
        raise ValueError("实际提交需要转存服务连接")
    config = client.read_data()
    accounts = [account for account in config.get("accounts", [])
                if account.get("name") == request.account]
    if len(accounts) != 1 or accounts[0].get("drive_type") != request.drive.value or accounts[0].get("enabled") is False:
        raise ValueError("转存账号不存在、未启用或网盘类型不一致")
    if not store.reserve_transfer(request):
        return store.transfer_status(request) or "reserved"
    existing = any(task.get("shareurl") == request.source_url
                   and task.get("savepath") == request.save_path
                   and task.get("account_name") == request.account
                   for task in config.get("tasklist", []))
    if existing:
        store.set_transfer_status(request, "submitted")
        return "submitted"
    try:
        client.add_task(payload)
    except UnknownOutcome:
        store.set_transfer_status(request, "unknown")
        return "unknown"
    except CasError:
        store.set_transfer_status(request, "failed")
        return "failed"
    store.set_transfer_status(request, "submitted")
    return "submitted"

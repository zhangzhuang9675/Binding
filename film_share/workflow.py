import re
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


def execute_resource_transfer(store: Store, client: CasClient, request: TransferRequest,
                              mode: str, *, service: str = '') -> dict:
    """Submit an explicit task using v0.8.18's real scheduler/run boundary.

    add_task persists a recurring task; run_script_now with a nonempty tasklist
    executes those tasks through TASKLIST without adding them to the scheduler.
    Neither response proves that any drive file was saved successfully.
    """
    if mode not in ('once', 'watch'):
        raise ValueError('转存执行方式不正确')
    payload = task_payload(request)

    def result(status, reason, *, scheduled=False):
        return {'status': status, 'reason': reason, 'scheduled': scheduled,
                'completion_verified': False}

    def prior_result(previous):
        if previous['work_key'] != request.work_key:
            return result('review', '此保存位置已有其他作品的提交记录，请先核对', scheduled=previous['scheduled'])
        status = previous['status']
        if status in ('unknown', 'reserved'):
            return result(status, '已有提交尚待核对，不能重复执行', scheduled=previous['scheduled'])
        if (previous['mode'] != mode or previous['source_url'] != request.source_url
                or previous['save_path'] != request.save_path):
            return result('review', '作品已有提交记录；修改来源、文件夹或执行方式后请先核对原任务', scheduled=previous['scheduled'])
        return result(status, '已有提交记录，未重复执行；实际保存结果仍需核实', scheduled=previous['scheduled'])

    previous = store.resource_submission(request, service)
    retry_failed = bool(previous and previous['status'] == 'failed' and not previous['scheduled']
        and previous['work_key'] == request.work_key and previous['source_url'] == request.source_url
        and previous['save_path'] == request.save_path and previous['mode'] == mode)
    if previous and not retry_failed:
        return prior_result(previous)
    # Respect reservations made by the earlier CLI transfer flow as well.
    legacy = store.transfer_status(request)
    if legacy and not store.db.execute("""SELECT 1 FROM resource_submissions
            WHERE work_key=? AND drive=? AND account=? AND save_path=?""",
            (request.work_key, request.drive.value, request.account, request.save_path)).fetchone():
        return result(legacy, '已有转存记录，请先核对原提交，未重复执行')
    config = client.read_data()
    accounts = [a for a in config['accounts'] if a.get('name') == request.account]
    if (request.account == 'auto' or len(accounts) != 1
            or accounts[0].get('drive_type', 'quark') != request.drive.value
            or not accounts[0].get('enabled', True)):
        return result('blocked', '当前转存账号已停用、移除、重名或网盘类型不一致')
    canonical_path = lambda path: re.sub('/+', '/', path).rstrip('/') or '/' if isinstance(path, str) else ''
    targets = [task for task in config['tasklist']
               if task.get('account_name') in (request.account, None, '', 'auto')
               and (canonical_path(task.get('savepath')) == canonical_path(request.save_path)
                    or task.get('shareurl') == request.source_url)]
    reused = False
    if targets:
        task = targets[0]
        reused = (mode == 'watch' and len(targets) == 1
                  and task.get('account_name') == request.account
                  and canonical_path(task.get('savepath')) == canonical_path(request.save_path)
                  and all(task.get(key) == payload[key] for key in
                          ('shareurl', 'pattern', 'replace', 'update_subdir', 'update_subdir_resave_mode'))
                  and not task.get('shareurl_ban') and not task.get('enddate')
                  and not str(task.get('startfid', '')).strip()
                  and not task.get('ignore_extension')
                  and ('runweek' not in task or task['runweek'] == [1, 2, 3, 4, 5, 6, 7]))
        if not reused:
            return result('review', '远端已有相同位置或来源的任务，请先核对执行方式与原任务，避免重复保存')
    if not store.reserve_resource_submission(request, service, mode, retry_failed=retry_failed):
        return prior_result(store.resource_submission(request, service))
    scheduled = reused
    if reused:
        store.update_resource_submission(request, service, 'submitted', scheduled=True)
        return result('submitted', '已复用远端追更任务；未重复添加或运行，实际保存结果仍需核实', scheduled=True)
    try:
        if mode == 'watch':
            client.add_task(payload)
            scheduled = True
            # Persist the acknowledged schedule before beginning another write.
            store.update_resource_submission(request, service, 'reserved', scheduled=True)
        client.run_tasks([payload])
    except UnknownOutcome:
        store.update_resource_submission(request, service, 'unknown', scheduled=scheduled)
        return result('unknown', '提交连接中断或响应不明确，请在转存服务核对后处理；不会自动重试', scheduled=scheduled)
    except CasError:
        status = 'submitted' if scheduled else 'failed'
        store.update_resource_submission(request, service, status, scheduled=scheduled)
        return result(status, '追更任务已登记，但本次立即运行被拒绝，请核对后台' if scheduled
                      else '转存服务拒绝了提交，请核对账号与后台状态', scheduled=scheduled)
    store.update_resource_submission(request, service, 'submitted', scheduled=scheduled)
    return result('submitted', '已登记追更并请求立即运行；实际保存结果仍需核实' if scheduled
                  else '已请求单次运行；实际保存结果仍需核实', scheduled=scheduled)

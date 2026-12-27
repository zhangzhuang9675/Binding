import re
import sqlite3
import threading
from urllib.parse import urlsplit

from .cas_client import CasClient, CasError, UnknownOutcome
from .models import Drive, DriveResult, TransferRequest
from .store import Store
from .transfer_runs import RunBusy


_HOSTS = {Drive.BAIDU: "pan.baidu.com", Drive.QUARK: "pan.quark.cn"}
_RUN_HEARTBEAT_INTERVAL = 30.0


class LocalStateUnconfirmed(Exception):
    """Remote write completed, but the local reservation could not be saved."""


def _call_with_lease(run_store, run_id, operation):
    """Keep a transfer run lease alive while a remote write is in flight."""
    if run_store is None:
        return operation()
    stop = threading.Event()

    def renew():
        while not stop.wait(_RUN_HEARTBEAT_INTERVAL):
            try:
                run_store.heartbeat(run_id)
            except Exception:
                # The remote call's outcome still needs reconciliation when a
                # local heartbeat fails; never turn that into a second write.
                pass

    worker = threading.Thread(target=renew, name='binding-transfer-lease', daemon=True)
    worker.start()
    try:
        return operation()
    finally:
        stop.set()
        worker.join(timeout=min(max(_RUN_HEARTBEAT_INTERVAL, 0.05), 1.0))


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
    pattern = request.pattern or ".*"
    if not isinstance(pattern, str) or len(pattern) > 200000:
        raise ValueError("集数筛选规则不正确")
    try:
        re.compile(pattern)
    except re.error:
        raise ValueError("集数筛选规则不正确") from None
    return {
        "taskname": request.formal_title.strip() or f"{request.work_key}:{request.drive.value}",
        "shareurl": request.source_url,
        "savepath": request.save_path,
        "account_name": request.account,
        "pattern": pattern,
        "replace": "",
        # The engine can copy new matching directories wholesale, bypassing the file filter.
        "update_subdir": "(?!)" if request.start_episode is not None else ".*",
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
        try:
            store.set_transfer_status(request, "submitted")
        except (KeyError, OSError, sqlite3.Error):
            # The remote task is already present, so never submit it again.
            # Keep the local result explicitly uncertain when its projection
            # cannot be persisted, allowing startup recovery or reconciliation.
            try:
                store.set_transfer_status(request, "unknown")
            except (KeyError, OSError, sqlite3.Error):
                pass
            return "unknown"
        return "submitted"
    try:
        client.add_task(payload)
    except UnknownOutcome:
        try:
            store.set_transfer_status(request, "unknown")
        except (KeyError, OSError, sqlite3.Error):
            pass
        return "unknown"
    except CasError:
        try:
            store.set_transfer_status(request, "failed")
        except (KeyError, OSError, sqlite3.Error):
            try:
                store.set_transfer_status(request, "unknown")
            except (KeyError, OSError, sqlite3.Error):
                pass
            return "unknown"
        return "failed"
    try:
        store.set_transfer_status(request, "submitted")
    except (KeyError, OSError, sqlite3.Error):
        try:
            store.set_transfer_status(request, "unknown")
        except (KeyError, OSError, sqlite3.Error):
            pass
        return "unknown"
    return "submitted"


def execute_resource_transfer(store: Store, client: CasClient, request: TransferRequest,
                              mode: str, *, service: str = '', run_store=None) -> dict:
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
        if previous['start_episode'] != request.start_episode:
            return result('review', '转存起始集数已修改，请先核对原任务的集数设置')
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
        return result('review' if request.start_episode is not None else legacy, '已有转存记录，请先核对原提交，未重复执行')
    config = client.read_data()
    accounts = [a for a in config['accounts'] if a.get('name') == request.account]
    if (request.account == 'auto' or len(accounts) != 1
            or accounts[0].get('drive_type', 'quark') != request.drive.value
            or not accounts[0].get('enabled', True)):
        return result('blocked', '当前转存账号已停用、移除、重名或网盘类型不一致')
    run = None
    scheduled = False
    if run_store is not None and service:
        from .remote_library import account_fingerprint
        try:
            run = run_store.start(
                service=service, work_key=request.work_key, drive=request.drive.value,
                account=request.account, account_fingerprint=account_fingerprint(accounts[0]),
                source_url=request.source_url, save_path=request.save_path, mode=mode,
                action='run_tasks' if mode == 'once' else 'add_task_and_run',
                task_summary_hash=account_fingerprint(payload),
                retry=retry_failed,
            )
        except RunBusy:
            # A different source for the same destination may already be in
            # flight.  Surface that durable lease as a normal running result
            # instead of letting the web request become an opaque HTTP 500.
            return result('running', '同一作品、账号和保存目录已有转存运行，请等待完成后再试')
        if run.get('reused'):
            status = run.get('status')
            if status in ('unknown', 'queued', 'running'):
                return result(status, '已有转存运行尚待核对，未重复执行', scheduled=False)
            if status == 'failed':
                return result('failed', '已有转存运行已失败，请确认来源和账号后显式重试', scheduled=False)
            if status == 'needs_review':
                return result('review', '已有转存运行需要核对，未重复执行', scheduled=False)
            if status == 'success':
                return result('submitted', '已有转存运行已结束，未重复执行；实际保存结果仍需核实', scheduled=False)
        run_store.heartbeat(run['id'])
        run_store.event(run['id'], 'dispatching', '已通过账号校验，准备调用转存服务')

    def finish_run(status, reason, *, stage=None, output_status=None):
        if run is not None:
            run_store.finish(run['id'], status, stage=stage or status,
                             error_code='' if status == 'success' else status,
                             error_message='' if status == 'success' else reason)
        return result(output_status or status, reason, scheduled=scheduled)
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
            return finish_run('needs_review', '远端已有相同位置或来源的任务，请先核对执行方式与原任务，避免重复保存',
                              output_status='review')
    if not store.reserve_resource_submission(request, service, mode, retry_failed=retry_failed):
        previous = store.resource_submission(request, service)
        if run is not None:
            stored_status = previous.get('status') if previous else ''
            finish_run(stored_status if stored_status in ('success', 'failed', 'unknown', 'needs_review') else 'needs_review',
                       '并发提交已存在，未重复执行', stage='deduplicated',
                       output_status=stored_status if stored_status in ('submitted', 'failed', 'unknown', 'review') else 'review')
        return prior_result(previous)
    scheduled = reused
    if reused:
        try:
            store.update_resource_submission(request, service, 'submitted', scheduled=True)
        except (KeyError, OSError, sqlite3.Error) as error:
            try:
                store.update_resource_submission(request, service, 'unknown', scheduled=False)
            except (KeyError, OSError, sqlite3.Error):
                pass
            return finish_run('unknown', '远端追更任务已存在，但本地状态未确认，请核对后勿重复提交',
                              stage='reconcile', output_status='unknown')
        return finish_run('success', '已复用远端追更任务；未重复添加或运行，实际保存结果仍需核实',
                          stage='reused', output_status='submitted')
    try:
        if run is not None:
            run_store.event(run['id'], 'remote_write', '正在请求转存服务执行任务')

        def remote_write():
            nonlocal scheduled
            if mode == 'watch':
                client.add_task(payload)
                scheduled = True
                # Persist the acknowledged schedule before beginning another write.
                try:
                    store.update_resource_submission(request, service, 'reserved', scheduled=True)
                except (KeyError, OSError, sqlite3.Error) as error:
                    raise LocalStateUnconfirmed from error
            client.run_tasks([payload])

        _call_with_lease(run_store if run is not None else None,
                         run['id'] if run is not None else None, remote_write)
    except LocalStateUnconfirmed:
        try:
            store.update_resource_submission(request, service, 'unknown', scheduled=scheduled)
        except (KeyError, OSError, sqlite3.Error):
            pass
        return finish_run('unknown', '远端已响应，但本地状态未确认，请核对后勿重复提交', stage='reconcile')
    except UnknownOutcome as error:
        try:
            store.update_resource_submission(request, service, 'unknown', scheduled=scheduled)
        except (KeyError, OSError, sqlite3.Error):
            pass
        reason = str(error).strip() or '提交连接中断或响应不明确'
        return finish_run('unknown', f'{reason}；请在转存服务核对后处理，不会自动重试', stage='unknown')
    except CasError as error:
        status = 'submitted' if scheduled else 'failed'
        local_state_ok = True
        try:
            store.update_resource_submission(request, service, status, scheduled=scheduled)
        except (KeyError, OSError, sqlite3.Error):
            local_state_ok = False
        reason = str(error).strip() or ('追更任务已登记，但本次立即运行被拒绝，请核对后台'
                                       if scheduled else '转存服务拒绝了提交，请核对账号与后台状态')
        if not local_state_ok:
            return finish_run('unknown', '远端响应失败，但本地状态未确认，请核对后勿重复提交',
                              stage='reconcile', output_status='unknown')
        return finish_run('failed',
                          ('追更任务已登记，但本次立即运行被拒绝：' + reason) if scheduled
                          else reason,
                          stage='scheduled' if scheduled else 'failed',
                          output_status='submitted' if scheduled else 'failed')
    try:
        store.update_resource_submission(request, service, 'submitted', scheduled=scheduled)
    except (KeyError, OSError, sqlite3.Error) as error:
        if run is not None:
            run_store.finish(run['id'], 'unknown', '远端已响应，但本地状态未确认',
                             stage='reconcile', error_code='local_state_unconfirmed',
                             retryable=False, next_action='核对远端任务和本地记录后再决定是否处理')
        return result('unknown', '远端已响应，但本地状态未确认，请核对后勿重复提交', scheduled=scheduled)
    return finish_run('success', '已登记追更并请求立即运行；实际保存结果仍需核实' if scheduled
                      else '已请求单次运行；实际保存结果仍需核实', stage='accepted',
                      output_status='submitted')

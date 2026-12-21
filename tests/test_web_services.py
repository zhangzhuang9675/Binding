import tempfile
import unittest
import json
import sqlite3
from unittest.mock import patch

from film_share.web_services import WebApp
from film_share.web_store import WebStore
from film_share.cas_client import CasError


class WebServicesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.apps = []
        self.app = self.new_app()

    def new_app(self):
        app = WebApp(self.temp.name)
        self.apps.append(app)
        return app

    def tearDown(self):
        for app in self.apps:
            app.project_sender.close()
            app.deliveries.close()
        self.temp.cleanup()

    def test_settings_persist_without_reading_back_token(self):
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "secret"})
        self.app.save_settings({"cas_token": "", "baidu_account": "main"})
        reopened = self.new_app()
        state = reopened.state()
        self.assertNotIn("secret", str(state))
        self.assertTrue(state["settings"]["cas_token_configured"])
        self.assertEqual(state["settings"]["baidu_account"], "main")
        self.assertEqual(reopened.credentials()[1], "secret")
        self.app.save_settings({"clear_cas_token": True})
        self.assertFalse(self.app.state()["settings"]["cas_token_configured"])

    def test_state_attention_is_stable_when_remote_read_fails_and_sender_is_offline(self):
        self.app.pair_sender_agent()
        with patch.object(self.app.remote, 'state', side_effect=CasError('private remote failure')):
            state = self.app.state()
        self.assertEqual(state['remote']['accounts'], [])
        self.assertFalse(state['remote']['active'])
        self.assertEqual(state['remote']['read_error'], '网盘状态暂时无法读取')
        self.assertIsInstance(state['attention'], list)
        self.assertIsInstance(state['summary'], dict)
        self.assertTrue(any(item['domain'] == 'sender' and item['code'] == 'offline'
                            for item in state['attention']))
        self.assertNotIn('private remote failure', str(state))

    def test_state_surfaces_failed_transfer_run_on_first_page_load(self):
        failed_run = {
            'id': 12, 'work_key': 'work:failed', 'status': 'failed',
            'error_message': '来源链接已失效', 'source_url': 'https://private.example',
        }
        with patch.object(self.app.transfer_runs, 'list', return_value=[failed_run]):
            state = self.app.state()
        self.assertEqual(state['transfer_runs'], [failed_run])
        self.assertTrue(any(item['domain'] == 'transfer' and item['id'] == 12
                            and item['message'] == '来源链接已失效'
                            for item in state['attention']))
        self.assertNotIn('private.example', str(state['attention']))

    def test_state_surfaces_module_read_failure_instead_of_reporting_empty_queue(self):
        with patch.object(self.app.deliveries, 'list', side_effect=sqlite3.Error('private db detail')):
            state = self.app.state()
        self.assertEqual(state['read_status']['delivery'], 'error')
        self.assertTrue(any(item['domain'] == 'state' and item['code'] == 'delivery_read_failed'
                            for item in state['attention']))
        self.assertNotIn('private db detail', str(state))

    def test_start_sender_agent_launches_supervisor_for_matching_local_config(self):
        token = self.app.pair_sender_agent()["token"]
        config_path = self.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": token}), encoding="utf-8")
        with patch.object(self.app.project_sender, "windows", True), patch("film_share.project_sender.ProcessJob.popen") as launch:
            result = self.app.start_sender_agent()
        self.assertEqual((result["started"], result["already_running"]), (True, False))
        self.assertEqual(launch.call_count, 1)
        command = launch.call_args.args[0]
        self.assertEqual(command[:3], [__import__("sys").executable, "-m", "film_share.sender_supervisor"])
        self.assertNotIn(token, json.dumps(result))

    def test_pairing_refreshes_existing_local_sender_config(self):
        config_path = self.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({
            "base_url": "http://127.0.0.1:18679",
            "token": "old-token",
            "qq": {"window_title_re": "^QQ$"},
        }), encoding="utf-8")
        token = self.app.pair_sender_agent()["token"]
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["token"], token)
        self.assertEqual(config["qq"], {"window_title_re": "^QQ$"})

    def test_start_sender_agent_does_not_launch_when_already_online(self):
        token = self.app.pair_sender_agent()["token"]
        config_path = self.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": token}), encoding="utf-8")
        self.app.agent_health.heartbeat({"instance_id": "fixture-agent", "state": "idle", "job_id": None})
        with patch.object(self.app.project_sender, "windows", True), patch("film_share.project_sender.ProcessJob.popen") as launch:
            result = self.app.start_sender_agent()
        self.assertEqual((result["started"], result["already_running"]), (False, True))
        launch.assert_not_called()

    def test_repair_does_not_replace_token_for_a_different_project_port(self):
        path = self.app.project_sender.config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        config = {"base_url": "http://127.0.0.1:24001", "token": "other-project"}
        path.write_text(json.dumps(config), encoding="utf-8")
        self.app.project_sender.port = 24002
        self.app.pair_sender_agent()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), config)

    def test_start_sender_agent_rejects_stale_pairing_without_launching(self):
        self.app.pair_sender_agent()
        config_path = self.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": "stale-token"}), encoding="utf-8")
        with patch.object(self.app.project_sender, "windows", True), patch("film_share.project_sender.ProcessJob.popen") as launch:
            with self.assertRaisesRegex(ValueError, "令牌不匹配"):
                self.app.start_sender_agent()
        launch.assert_not_called()

    def test_start_sender_agent_ignores_stale_status_pid_and_stops_only_its_owned_job(self):
        token = self.app.pair_sender_agent()["token"]
        config_path = self.app.data_dir / "sender" / "sender.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"base_url": "http://127.0.0.1:18679", "token": token}), encoding="utf-8")
        (config_path.with_name("sender-supervisor-status.json")).write_text(
            json.dumps({"state": "running", "child_pid": 12345}), encoding="utf-8")
        (config_path.with_name("sender-status.json")).write_text(
            json.dumps({"state": "error"}), encoding="utf-8")
        owner = self.app.project_sender
        with patch.object(owner, "windows", True), patch("film_share.project_sender.ProcessJob") as jobs, \
             patch("os.kill", side_effect=AssertionError("stale PID must never be signalled")):
            job = jobs.return_value
            job.popen.return_value.poll.return_value = None
            self.assertTrue(self.app.start_sender_agent()["started"])
            self.assertTrue(self.app.start_sender_agent()["already_running"])
            job.popen.assert_called_once()
            owner.close()
            job.close.assert_called_once()
            job.popen.return_value.wait.assert_called_once()
            with self.assertRaisesRegex(ValueError, "正在关闭"):
                self.app.start_sender_agent()

    def _migration_task(self, *, title="示例剧", source="https://pan.baidu.com/s/source", path="/影视/示例剧", name=None):
        return {
            "taskname": name or title, "account_name": "百度账号", "shareurl": source,
            "savepath": path, "cookie": "PRIVATE-COOKIE", "token": "PRIVATE-TOKEN",
        }

    def _migration_resource(self, *, title="示例剧", year=2026, season=1,
                           source="https://pan.baidu.com/s/source", folder="示例剧"):
        return self.app.save_resource({
            "title": title, "year": year, "season": season, "source_page": "",
            "description": "第1集", "baidu_url": source, "quark_url": "",
            "baidu_folder": folder, "quark_folder": "", "poster_url": "",
        })

    def _prepare_migration(self, tasks):
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "PRIVATE-SERVICE-TOKEN",
                                "baidu_save_path": "/影视"})
        with patch.object(self.app, "_read_transfer_data",
                          return_value={"accounts": [{"name": "百度账号", "drive_type": "baidu", "enabled": True,
                                                      "cookie": "PRIVATE-ACCOUNT-COOKIE"}],
                                        "tasklist": tasks}):
            return self.app.migration_associations()

    def test_migration_associations_unique_suggestion_is_redacted_and_read_only(self):
        resource = self._migration_resource()
        task = self._migration_task()
        result = self._prepare_migration([task])
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["counts"]["suggested"], 1)
        row = result["tasks"][0]
        self.assertEqual(row["status"], "suggested")
        self.assertEqual(row["candidates"][0]["resource_id"], resource["id"])
        self.assertEqual(row["candidates"][0]["confidence"], "high")
        self.assertNotIn("PRIVATE-COOKIE", json.dumps(result))
        self.assertNotIn("PRIVATE-TOKEN", json.dumps(result))
        self.assertNotIn("PRIVATE-SERVICE-TOKEN", json.dumps(result))
        self.assertEqual(self.app.transfer_links.associations(resource["work_key"])["tasks"], [])

    def test_migration_associations_multiple_candidates_require_review(self):
        source = "https://pan.baidu.com/s/duplicate"
        first = self._migration_resource(title="示例剧", year=2026, source=source, folder="示例剧")
        second = self._migration_resource(title="示例剧特别篇", year=2027, source=source, folder="示例剧")
        result = self._prepare_migration([self._migration_task(source=source)])
        row = result["tasks"][0]
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(len(row["candidates"]), 2)
        self.assertTrue(all(candidate["needs_review"] for candidate in row["candidates"]))
        self.assertEqual({candidate["resource_id"] for candidate in row["candidates"]}, {first["id"], second["id"]})

    def test_migration_associations_unmatched_task_is_explicit(self):
        result = self._prepare_migration([self._migration_task(source="https://pan.baidu.com/s/missing")])
        row = result["tasks"][0]
        self.assertEqual(row["status"], "unmatched")
        self.assertEqual(row["candidates"], [])
        self.assertIn("没有对应", row["reason"])

    def test_migration_associations_generates_directory_review_without_binding(self):
        task = self._migration_task(title="示例剧", name="百度--示例剧", source="https://pan.baidu.com/s/missing")
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "PRIVATE-SERVICE-TOKEN",
                                "baidu_save_path": "/影视"})
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute(
                "INSERT INTO remote_folders(service,drive,account,account_fingerprint,fid,name,path) VALUES(?,?,?,?,?,?,?)",
                (self.app.service_id(), "baidu", "百度账号", "", "/示例剧", "示例剧", "/影视/示例剧"),
            )
        with patch.object(self.app, "_read_transfer_data", return_value={
            "accounts": [{"name": "百度账号", "drive_type": "baidu", "enabled": True}],
            "tasklist": [task],
        }):
            result = self.app.migration_associations()
        row = result["tasks"][0]
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(row["candidates"], [])
        self.assertEqual(len(row["directory_candidates"]), 1)
        self.assertEqual(row["directory_candidates"][0]["suggested_title"], "示例剧")
        self.assertTrue(row["directory_candidates"][0]["needs_review"])

    def test_migration_confirmation_reuses_guarded_task_link_and_detects_task_change(self):
        resource = self._migration_resource()
        task = self._migration_task()
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "PRIVATE-SERVICE-TOKEN",
                                "baidu_save_path": "/影视"})
        snapshot = {"accounts": [{"name": "百度账号", "drive_type": "baidu", "enabled": True}],
                    "tasklist": [task]}
        with patch.object(self.app, "_read_transfer_data", return_value=snapshot), \
             patch.object(self.app.transfer_links, "task_reader", return_value=snapshot):
            review = self.app.migration_associations()
            row = review["tasks"][0]
            candidate = row["candidates"][0]
            confirmed = self.app.migration_association_confirm({
                "resource_id": resource["id"], "task_index": row["task_index"], "task_key": row["task_key"]})
            self.assertTrue(confirmed["confirmed"])
            linked = self.app.migration_associations()
            self.assertEqual(linked["tasks"][0]["status"], "linked")
            changed = {**task, "shareurl": "https://pan.baidu.com/s/changed"}
            changed_snapshot = {"accounts": [{"name": "百度账号", "drive_type": "baidu", "enabled": True}],
                                "tasklist": [changed]}
            with patch.object(self.app, "_read_transfer_data", return_value=changed_snapshot), \
                 patch.object(self.app.transfer_links, "task_reader", return_value=changed_snapshot):
                with self.assertRaises(ValueError):
                    self.app.migration_association_confirm({
                        "resource_id": resource["id"], "task_index": row["task_index"], "task_key": row["task_key"]})

    def test_invalid_settings_do_not_partially_overwrite(self):
        self.app.save_settings({"baidu_account": "before"})
        for payload in ({"baidu_account": "after", "quark_save_path": "../bad"}, {"cas_base_url": "http://u:secret@example.com"}, {"message_template": "{title.__class__}"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.save_settings(payload)
        self.assertEqual(self.app.state()["settings"]["baidu_account"], "before")

    def test_group_identity_is_per_channel_and_updates_survive_reopen(self):
        group = self.app.save_group({"channel": "qq", "identifier": "123", "name": "测试群", "enabled": True})
        with self.assertRaises(ValueError):
            self.app.save_group({"channel": "qq", "identifier": "123", "name": "重复", "enabled": True})
        xhs = self.app.save_group({"channel": "xiaohongshu", "name": "另一个渠道", "enabled": False})
        self.assertEqual(xhs["identifier"], "另一个渠道")
        with self.assertRaisesRegex(ValueError, "同名群聊"):
            self.app.save_group({"channel": "xiaohongshu", "name": "另一个渠道", "enabled": True})
        self.app.save_group({**group, "enabled": False})
        self.assertFalse(self.new_app().state()["groups"][0]["enabled"])
        self.app.delete_group(group["id"])
        self.assertEqual(len(self.app.state()["groups"]), 1)

    def test_explicit_targets_are_checked_as_a_set_before_queueing(self):
        qq = self.app.save_group(dict(channel='qq', name='测试', identifier='123'))
        xhs = self.app.save_group(dict(channel='xiaohongshu', name='测试'))
        payload = dict(message=dict(title='标题', text='正文'), operation_id='once',
                       group_ids=[qq['id'], xhs['id']], expected_targets={
                           str(qq['id']): ['qq', '测试', '123'], str(xhs['id']): ['xiaohongshu', '测试', '']})
        for invalid in (None, [], [qq['id'], 99]):
            with self.assertRaises(ValueError):
                self.app.delivery_enqueue(dict(payload, group_ids=invalid))
        self.app.save_group(dict(qq, identifier='456'))
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.app.delivery_enqueue(payload)
        self.app.save_group(dict(qq, enabled=False))
        with self.assertRaisesRegex(ValueError, '停用'):
            self.app.delivery_enqueue(payload)
        self.assertEqual(self.app.deliveries.list(), [])
        self.app.save_group(qq)
        first = self.app.delivery_enqueue(payload)
        self.assertEqual(self.app.delivery_enqueue(payload), first)
        self.assertEqual(len(self.app.deliveries.list()), 2)

    def test_group_history_never_transfers_to_a_different_recipient(self):
        group = self.app.save_group(dict(channel='qq', name='测试', identifier='123'))
        job = self.app.delivery_enqueue(dict(message=dict(title='测试', text='正文')))[0]
        self.app.delivery_claim({'id': job['id']})
        self.app.delivery_finish(dict(id=job['id'], status='failed', error='模拟故障'))
        latest = self.app.state()['groups'][0]['last_delivery']
        self.assertEqual(set(latest), {'id', 'status', 'updated_at'})
        self.assertEqual(latest['status'], 'failed')
        self.app.save_group(dict(group, identifier='456'))
        self.assertNotIn('last_delivery', self.app.state()['groups'][0])
        self.assertEqual(self.app.delivery_retry({'id': job['id']})['status'], 'cancelled')
        self.assertIsNone(self.app.deliveries.claim_next())

    def test_active_subscription_requires_explicit_target_change(self):
        group = self.app.save_group(dict(channel='xiaohongshu', name='旧群'))
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute("""INSERT INTO update_subscriptions
                (service,work_key,enabled,group_ids,urls,cursor,announced,status,message)
                VALUES ('demo','work',1,?,'{}',0,'[]','waiting_update','')""", (json.dumps([group['id']]),))
        with self.assertRaisesRegex(ValueError, '移除该目标'):
            self.app.save_group(dict(group, name='新群'))
        self.assertFalse(self.app.save_group(dict(group, enabled=False))['enabled'])

    def test_stale_tab_cannot_confirm_a_later_attempt(self):
        self.app.save_group(dict(channel='qq', name='测试', identifier='123'))
        job = self.app.delivery_enqueue(dict(message=dict(title='测试', text='正文')))[0]
        request = dict(id=job['id'], expected_attempts=1)
        self.app.delivery_claim({'id': job['id']})
        self.app.deliveries.recover_orphans()
        self.app.delivery_reconcile(dict(request, status='failed'))
        self.app.delivery_retry(request)
        self.app.delivery_claim({'id': job['id']})
        self.app.deliveries.recover_orphans()
        with self.assertRaisesRegex(ValueError, '发送次数已变化'):
            self.app.delivery_reconcile(dict(request, status='sent'))
        self.assertEqual(self.app.deliveries.get(job['id'])['status'], 'unknown')

    def test_reconciliation_and_audit_are_atomic(self):
        self.app.save_group(dict(channel='qq', name='测试', identifier='123'))
        job = self.app.delivery_enqueue(dict(message=dict(title='测试', text='正文')))[0]
        self.app.delivery_claim({'id': job['id']})
        self.app.deliveries.recover_orphans()
        with WebStore(self.app.web_path) as store, store.db:
            store.db.execute("""CREATE TRIGGER abort_log BEFORE INSERT ON activity
                BEGIN SELECT RAISE(ABORT, 'simulated fault'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.delivery_reconcile(dict(id=job['id'], status='failed'))
        self.assertEqual(self.app.deliveries.get(job['id'])['status'], 'unknown')
        with self.assertRaises(ValueError):
            self.app.delivery_retry({'id': job['id']})

    def test_delivery_enqueue_rejects_unsupported_channel_and_images(self):
        qq = self.app.save_group({"channel": "qq", "identifier": "100", "name": "QQ群", "enabled": True})
        channel = self.app.save_group({"channel": "qq_channel", "identifier": "guild",
                                       "subchannel": "影视", "name": "频道", "enabled": True})

        with self.assertRaisesRegex(ValueError, "QQ 频道/子频道尚未接入"):
            self.app.delivery_enqueue({"group_ids": [channel["id"]],
                                       "message": {"title": "标题", "text": "正文"}})
        with self.assertRaisesRegex(ValueError, "图片任务暂不支持"):
            self.app.delivery_enqueue({"group_ids": [qq["id"]],
                                       "message": {"title": "标题", "text": "正文", "poster_path": "poster.png"}})

        jobs = self.app.delivery_enqueue({"message": {"title": "标题", "text": "正文"}})
        self.assertEqual([job["target_channel"] for job in jobs], ["qq"])

    def test_preview_uses_template_and_rejects_unverified_domain(self):
        data = {"title": "示例剧", "progress": "第6集", "baidu_url": "https://pan.baidu.com/s/example", "quark_url": ""}
        preview = self.app.preview(data)
        self.assertIn("示例剧", preview["text"])
        self.assertIn(data["baidu_url"], preview["text"])
        self.assertFalse(preview["sent"])
        for update in ({"baidu_url": "https://evil.example/s/test"}, {"baidu_url": ""}, {"template": "{password}"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.app.preview({**data, **update})

    def test_import_is_validated_before_write_and_match_can_be_confirmed(self):
        folder = {"drive": "quark", "account": "q", "folder_id": "1", "name": "示-例-剧", "path": "/示-例-剧"}
        with self.assertRaises(ValueError):
            self.app.import_inventory([folder, {"drive": "invalid"}])
        self.assertEqual(self.app.inventory("", 1)["total"], 0)
        self.app.import_inventory([folder])
        self.assertEqual(self.app.inventory("示", 1)["total"], 1)
        work = {"title": "示例剧", "year": 2026, "season": 1}
        self.assertEqual(self.app.match(work)["status"], "review")
        self.assertEqual(self.app.match({**work, **{key: folder[key] for key in ("drive", "account", "folder_id")}}, confirm=True)["status"], "confirmed")
        self.assertEqual(self.app.match(work)["status"], "confirmed")

    def test_confirming_one_drive_keeps_other_drive_available_to_confirm(self):
        folders = [
            {"drive": "baidu", "account": "b", "folder_id": "b1", "name": "示-例-剧", "path": "/示-例-剧"},
            {"drive": "quark", "account": "q", "folder_id": "q1", "name": "示例据", "path": "/示例据"},
        ]
        self.app.import_inventory(folders)
        work = {"title": "示例剧", "year": 2026, "season": 1}
        first = self.app.match({**work, **{key: folders[0][key] for key in ("drive", "account", "folder_id")}}, confirm=True)
        self.assertEqual(len(first["folders"]), 2)
        self.assertEqual(sum(f["confirmed"] for f in first["folders"]), 1)
        second = self.app.match({**work, **{key: folders[1][key] for key in ("drive", "account", "folder_id")}}, confirm=True)
        self.assertTrue(all(f["confirmed"] for f in second["folders"]))

    def test_failed_probe_clears_prior_success_after_restart(self):
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "test-only"})
        with patch('film_share.web_services.CasClient.read_data', side_effect=[{"accounts": [], "tasklist": []}, CasError("offline")]):
            self.app.probe()
            self.assertIsNotNone(self.app.state()["probe"])
            with self.assertRaises(CasError):
                self.app.probe()
        self.assertIsNone(self.new_app().state()["probe"])

    def test_remote_action_retries_only_failed_directories_after_probe(self):
        self.app.save_settings({"cas_base_url": "http://127.0.0.1:5005", "cas_token": "test-only"})
        result = {"queued": 2}
        with patch.object(self.app, "probe", return_value={"accounts": []}), \
             patch.object(self.app.remote, "retry_failed", return_value=result) as retry:
            self.assertEqual(
                self.app.remote_action(
                    "retry-failed", {"drive": "baidu", "account": "示例账号"}
                ),
                result,
            )
        retry.assert_called_once_with(
            self.app.service_id(), "baidu", "示例账号"
        )

    def test_remote_retry_failed_refreshes_service_before_requeueing(self):
        expected = {"queued": 2}
        with patch.object(self.app, "credentials", return_value=("http://127.0.0.1:5005", "test-only")), \
             patch("film_share.web_services.service_identity", return_value="service-id"), \
             patch.object(self.app, "probe") as probe, \
             patch.object(self.app.remote, "retry_failed", return_value=expected) as retry:
            result = self.app.remote_action("retry-failed", {})

        self.assertEqual(result, expected)
        probe.assert_called_once_with()
        retry.assert_called_once_with("service-id", None, None)

    def test_resource_sources_have_default_and_can_be_replaced(self):
        self.assertEqual(self.app.state()["settings"]["resource_sources"][0]["url"], "https://www.swangpan.com/")
        saved = self.app.save_sources({"sources": [{"id": "one", "name": "来源一", "url": "https://example.com/", "enabled": True}]})
        self.assertEqual(saved["sources"][0]["name"], "来源一")
        self.assertEqual(self.new_app().state()["settings"]["resource_sources"][0]["url"], "https://example.com/")
        with self.assertRaises(ValueError):
            self.app.save_sources({"sources": [{"id": "one", "name": "", "url": "https://example.com/", "enabled": True}]})

    def test_resource_sources_keep_adapter_kind_and_reject_unknown_kind(self):
        saved = self.app.save_sources({"sources": [{"id": "feed", "name": "RSS", "url": "https://example.com/feed.xml", "kind": "rss", "search_param": "q", "page_param": "p", "enabled": True}]})
        self.assertEqual(saved["sources"][0]["kind"], "rss")
        self.assertEqual(self.new_app().state()["settings"]["resource_sources"][0]["search_param"], "q")
        with self.assertRaises(ValueError):
            self.app.save_sources({"sources": [{"id": "bad", "name": "坏来源", "url": "https://example.com/", "kind": "telegram", "enabled": True}]})

    def test_resource_source_check_is_read_only(self):
        self.app.save_sources({"sources": [{"id": "one", "name": "来源一", "url": "https://example.com/", "enabled": True}]})
        with patch("film_share.web_services.resource_discovery.probe", return_value={"source_id": "one", "status": "available"}) as probe:
            self.assertEqual(self.app.check_resource_source({"source_id": "one"})["status"], "available")
        probe.assert_called_once()

# Binding 高价值可靠性优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把转存、追更、来源修复、网盘扫描和更新通知连接成可恢复、可审计、可限频的连续流程，并在网页中展示可以实际处理的状态。

**Architecture:** 在 `WebStore` 中以版本化迁移增加执行记录、来源健康、目标快照和账号健康数据；现有 `Store`、`followups`、`remote_library`、`update_notifications` 继续作为业务入口和兼容投影。所有远程写操作先建立幂等运行记录，结果不明进入 `unknown` 并只允许只读核对；目录读取只在完整快照确认后驱动自有分享和通知。网页只返回脱敏摘要，执行端和网盘凭据继续留在部署设备。

**Tech Stack:** Python 3, SQLite, `unittest`, 现有 cloud-auto-save v0.8.18 内置引擎，React/Vite 前端，Windows 桌面执行端。

**Spec:** `docs/superpowers/specs/2026-11-15-high-value-reliability-design.md`

## Global Constraints

- 继续使用现有 Python、SQLite、`WebStore`、内置 cloud-auto-save v0.8.18、`followups`、`remote_library`、`integration_repairs` 和发送队列。
- 不引入 CASX 的 302、STRM、TMDB、媒体库、机器人通知或更多网盘适配器，也不修改 `vendor/cloud-auto-save`。
- 敏感信息只留在部署设备的引擎配置和执行端配置中；API 不返回 Cookie、令牌、访问码或完整引擎任务配置。
- 来源链接不能代替自有分享链接；首次完整快照只建立基线，只有确认自有网盘新增正片并验证自有分享后才创建通知。
- 重复点击、重试、重启不得造成重复转存或重复发送；写入或发送结果不明必须进入 `unknown`/核对流程。
- 测试只使用临时 SQLite、虚构账号和模拟客户端，不连接真实网盘、QQ 或小红书。
- 后端测试使用 `E:\test\binding-engine-venv\Scripts\python.exe`；网页修改后执行 `npm ci`、`npm run build` 并提交 `film_share/static/`。

---

### Task 1: 版本化可靠性数据迁移

**Files:**
- Modify: `film_share/web_store.py`
- Test: `tests/test_web_store_schema.py`
- Test: `tests/test_reliability_schema.py`

**Interfaces:**
- Consumes: existing `WebStore(path)` initialization and schema versions 1–4.
- Produces: idempotent schema versions 5–8 and tables `transfer_runs`, `transfer_run_events`, `source_link_health`, `source_repair_attempts`, `destination_snapshots`, `destination_snapshot_entries`; adds `remote_accounts.last_request_at`, `backoff_until`, `consecutive_failures`, `last_error_code` and `remote_queue.next_retry_at`.

- [ ] **Step 1: Write failing migration tests**

  Add tests that open a v4 fixture and assert versions 5–8, required columns, indexes, and preserved rows; open the database twice and assert no duplicate migration side effects; insert version 9 and assert `WebStore` rejects it; assert migration DDL does not contain token/cookie fields.

- [ ] **Step 2: Run migration tests to verify failure**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_reliability_schema -v` and confirm the new version/table assertions fail against the current schema.

- [ ] **Step 3: Implement ordered migrations**

  Replace the current “insert all versions” shortcut with a `BEGIN IMMEDIATE` migration loop. Version 5 creates execution tables and a unique operation index; version 6 creates source health/repair tables; version 7 creates snapshot tables and indexes; version 8 adds remote health/retry columns. Empty databases still receive the base tables, v1–v4 compatibility columns, then each new version. Existing rows and `transfer_task_links` uniqueness remain unchanged.

- [ ] **Step 4: Run migration and existing schema tests**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_reliability_schema tests.test_web_store_schema -v` and confirm all pass.

- [ ] **Step 5: Commit**

  `git add film_share/web_store.py tests/test_web_store_schema.py tests/test_reliability_schema.py` then commit `feat: add reliability schema migrations`.

### Task 2: Transfer execution records and recovery

**Files:**
- Create: `film_share/transfer_runs.py`
- Modify: `film_share/workflow.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Test: `tests/test_transfer_runs.py`
- Test: `tests/test_workflow.py`
- Test: `tests/test_web_services.py`

**Interfaces:**
- Consumes: Task 1 tables; existing `submit_transfer`, `resources.submit`, `integration_repairs`, and task/account fingerprints.
- Produces: `TransferRunStore.start(...) -> dict`, `.event(run_id, stage, message, data=None) -> None`, `.heartbeat(run_id) -> bool`, `.finish(run_id, status, error_code='', error_message='', stats=None) -> dict`, `.recover_stale(now=None, lease_seconds=120) -> int`, `.get(run_id) -> dict`, `.list(work_key=None, limit=100) -> list[dict]`; HTTP `GET /api/transfer-runs` and `GET /api/transfer-runs/<id>` return only sanitized fields.

- [ ] **Step 1: Write failing execution tests**

  Cover idempotent operation keys, concurrent lease rejection, event length and credential redaction, explicit success/failure, stale running→aborted, unknown results that cannot be auto-replayed, and account fingerprint changes producing `needs_review`.

- [ ] **Step 2: Run the focused tests to verify failure**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_transfer_runs -v` and confirm the module/API is absent.

- [ ] **Step 3: Implement the append-only store**

  Normalize the operation key from service/work/drive/account fingerprint/source URL/save path/mode/action. Use `BEGIN IMMEDIATE` for lease acquisition and finish transitions. Store only bounded, sanitized messages and summary JSON. `recover_stale` marks old `running` records `aborted` with a restart reason; `unknown` is accepted only by `finish` or a dedicated read-only reconciliation method and never calls the engine.

- [ ] **Step 4: Integrate transfer submission without replay**

  In `workflow.submit_transfer` and `web_services.save_resource`, create a queued/running record before a remote write, emit stage events, map explicit adapter failures to `failed`, adapter success to `success`, and timeout/unclear responses to `unknown`. Existing task reuse creates a `success`/`reused` record without another engine write. Keep current `resource_submissions`, `transfers`, and `integration_repairs` projections intact.

- [ ] **Step 5: Add sanitized HTTP read endpoints and recovery on startup**

  Register the two read-only routes, call `recover_stale` during web service startup, and expose only status, stage, drive/account names, paths, timestamps, attempt number, and safe error text. Add server tests that assert token, cookie, access code, and raw engine payload never appear.

- [ ] **Step 6: Run focused workflow and web tests**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_transfer_runs tests.test_workflow tests.test_web_services tests.test_web_server -v`.

- [ ] **Step 7: Commit**

  Commit `feat: record recoverable transfer executions`.

### Task 3: Source health and safe repair

**Files:**
- Create: `film_share/source_health.py`
- Modify: `film_share/followup.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Test: `tests/test_source_health.py`
- Test: `tests/test_followup.py`
- Test: `tests/test_followup_associations.py`

**Interfaces:**
- Consumes: Task 1 source tables; existing `Followups`, `find_replacement`, account validation, compare-and-swap task checks, and `transfer_task_links`.
- Produces: `SourceHealthStore.record(...) -> dict`, `.get(followup_id) -> dict`, `.start_repair(...) -> int`, `.record_candidate(...) -> None`, `.repair_state(...) -> dict`; follow-up checks persist `available`, `invalid`, `unavailable`, `auth_required`, or `needs_review` separately.

- [ ] **Step 1: Write failing source-state and repair tests**

  Assert temporary unavailability does not replace a source, invalid source with one unambiguous higher-progress candidate enters repair and preserves save path, ambiguous candidates enter `needs_review`, unknown mutation results remain `reconciling`, and successful replacement appends a successor transfer link while retaining the old link as history.

- [ ] **Step 2: Run focused tests to verify failure**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_source_health -v` and verify the new store and state projection are missing.

- [ ] **Step 3: Implement health and candidate evidence persistence**

  Add bounded error codes/messages, progress summaries, retry timestamps and manual-review flags. Candidate records contain only public summaries and hashes, never access codes or credentials. Add a unique active repair per service/followup/old task key.

- [ ] **Step 4: Integrate follow-up checks**

  Project existing follow-up source results before replacement. Permit replacement only for `invalid`, exact drive/identity evidence, complete candidate directory, strictly higher confirmed progress, and unchanged destination account/path. Use compare-and-swap before mutating; on unclear response persist `reconciling` and do not issue a second write.

- [ ] **Step 5: Expose safe repair status**

  Add read-only follow-up health/repair data to the existing work detail response. Keep old follow-up payload compatibility and keep deleted registration records separate from repair history.

- [ ] **Step 6: Run follow-up regression tests**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_source_health tests.test_followup tests.test_followup_associations tests.test_followup_http tests.test_followup_bridge -v`.

- [ ] **Step 7: Commit**

  Commit `feat: track and safely repair invalid sources`.

### Task 4: Destination snapshots and incremental progress

**Files:**
- Create: `film_share/destination_snapshots.py`
- Modify: `film_share/followup.py`
- Modify: `film_share/update_notifications.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Test: `tests/test_destination_snapshots.py`
- Test: `tests/test_update_notifications.py`
- Test: `tests/test_followup.py`

**Interfaces:**
- Consumes: Task 1 snapshot tables; existing remote folder/file reads, follow-up baseline, own-share verification, and notification prerequisites.
- Produces: `DestinationSnapshotStore.capture(...) -> dict`, `.compare(previous, current) -> dict`, `.latest(work_key, drive, account) -> dict | None`, `.history(...) -> list[dict]`; complete snapshots update baseline, partial snapshots remain historical and cannot notify.

- [ ] **Step 1: Write failing snapshot tests**

  Cover first complete baseline with no notification, new file and size change detection, partial/unavailable preservation of the previous complete snapshot, duplicate content hash de-duplication, account/task fingerprint isolation, and bounded episode detail.

- [ ] **Step 2: Run snapshot tests to verify failure**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_destination_snapshots -v` and confirm the store is absent.

- [ ] **Step 3: Implement canonical snapshot capture and comparison**

  Canonicalize entries by relative path/file ID/size, hash the canonical form, persist complete snapshots before advancing the baseline pointer, and retain the previous complete pointer on partial reads. Cap detail to 500 names and never write raw credentials.

- [ ] **Step 4: Integrate follow-up and notification prerequisites**

  Replace ad-hoc baseline-only comparison with snapshot IDs while retaining the old JSON baseline for compatibility. `update_notifications` consumes only complete snapshot deltas, then requires a verified own share; source URLs or engine task state alone cannot create an update.

- [ ] **Step 5: Add work detail summary fields**

  Include per-drive latest progress, snapshot time, completeness and latest issue in existing work detail responses, keeping the compact default and detailed sections behind the existing UI expansion.

- [ ] **Step 6: Run update and follow-up tests**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_destination_snapshots tests.test_update_notifications tests.test_followup tests.test_update_notifications_http -v`.

- [ ] **Step 7: Commit**

  Commit `feat: persist destination snapshots for incremental updates`.

### Task 5: Remote scan rate limiting and account health

**Files:**
- Modify: `film_share/remote_library.py`
- Modify: `film_share/web_store.py` (only if migration compatibility needs a correction)
- Modify: `film_share/web_server.py`
- Test: `tests/test_remote_library.py`
- Test: `tests/test_remote_rate_limits.py`

**Interfaces:**
- Consumes: Task 1 remote health columns, current generation/cancel barriers, and `CasError` classification.
- Produces: `RemoteLibrary` request gate with per-account minimum interval, finite retry/backoff/jitter, `next_retry_at` queue behavior, and state fields `health`, `last_probe_at`, `last_success_at`, `consecutive_failures`, `cooldown_until`, `last_error_code` without fingerprints.

- [ ] **Step 1: Write failing rate-limit tests**

  Use a fake clock/client to assert one in-flight request per account, minimum one-second spacing, retry cooldown progression capped at 15 minutes, 401/403 identity errors do not auto-retry, other accounts continue, generation changes discard late results, and startup converts running queue rows back to pending.

- [ ] **Step 2: Run focused tests to verify failure**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_remote_rate_limits -v` and confirm rate gates and fields are missing.

- [ ] **Step 3: Implement persistent request gate and error classification**

  Add `last_request_at` and `backoff_until` checks before the network call, update per-directory `next_retry_at`, classify auth/identity/network/timeout/partial errors, and use bounded exponential backoff with ±20% jitter. Keep DB locks outside network calls.

- [ ] **Step 4: Separate account health from scan status**

  Update `discover`, `process_next`, retry and cancel paths so authentication/identity errors disable only that account, network errors mark it degraded with cooldown, successful probes clear failure counters, and old folders remain visible as stale evidence.

- [ ] **Step 5: Expose safe state and verify compatibility**

  Add health fields to the remote state response without returning account fingerprints, tokens, cookies or full account data. Preserve existing retry-failed and generation semantics.

- [ ] **Step 6: Run remote regression tests**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest tests.test_remote_rate_limits tests.test_remote_library tests.test_remote_http tests.test_catalog_tree -v`.

- [ ] **Step 7: Commit**

  Commit `feat: rate-limit remote scans and track account health`.

### Task 6: Work detail UI, operations visibility, and maintenance documentation

**Files:**
- Modify: `web/src/work-detail.jsx`
- Modify: `web/src/work-detail-model.js`
- Modify: `web/src/work-detail.css`
- Modify: `web/src/api.js` if new read endpoints need typed helpers
- Modify: `README.md`
- Modify: `docs/MAINTAINING.md`
- Test: `web/src/work-detail-model.test.mjs`

**Interfaces:**
- Consumes: Task 2–5 sanitized work detail, execution, source repair, snapshot, and remote health responses.
- Produces: compact default work detail with identity, dual-drive progress, sharing, follow-up, notification and current issue; expandable source/repair/run/snapshot details; status labels for account error, scan waiting, source invalid, executor offline and manual review.

- [ ] **Step 1: Write failing model/UI tests**

  Add model cases for each status label, red failure reasons, compact default fields without year, and safe rendering when optional detail arrays are absent. Assert raw credential-looking fields are ignored.

- [ ] **Step 2: Run frontend tests to verify failure**

  Run `npm ci` and `npm test -- --runInBand` (or the repository’s configured equivalent) in `web`; confirm new model assertions fail.

- [ ] **Step 3: Implement detail sections and refresh behavior**

  Add the fixed work detail route and sections, with source links and run details collapsed by default. Refresh only on explicit user action for directory/share data, preserve existing copy/share actions, and show five-second toast notifications for success/error. Keep sensitive fields out of the DOM.

- [ ] **Step 4: Document operating and recovery flows**

  Document manual start, migration, run recovery, unknown-result reconciliation, source repair review, snapshot completeness, rate-limit behavior, and test commands using repository-relative paths only. Do not document a personal machine address or credentials.

- [ ] **Step 5: Build and verify frontend**

  Run `npm ci` and `npm run build` in `web`; inspect generated `film_share/static/` and ensure it is included in the change.

- [ ] **Step 6: Commit**

  Commit `feat: expose reliability state in work details`.

### Task 7: Cross-module verification and delivery

**Files:**
- Modify: `.superpowers/sdd/` ledger artifacts only (git-ignored)

- [ ] **Step 1: Run backend regression suite**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m unittest discover -s tests -v`.

- [ ] **Step 2: Run static and repository checks**

  Run `E:\test\binding-engine-venv\Scripts\python.exe -m compileall film_share tests`, `git diff --check`, and `git status --short`; review every changed file and confirm no `data/`, `.env`, cookies, tokens, personal paths or real service output is staged.

- [ ] **Step 3: Run the frontend build check again after all merges**

  Run `npm run build` in `web` and confirm generated assets match the source build.

- [ ] **Step 4: Review API redaction and migration compatibility**

  Run the schema future-version, credential-redaction, unknown-outcome, partial-snapshot and account-isolation tests together; inspect route responses for raw engine payloads.

- [ ] **Step 5: Push the branch**

  After all tests pass and the worktree contains only this plan’s changes, run `git push origin codex/work-details-20261111` and record the final commit IDs in the completion report.

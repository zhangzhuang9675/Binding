# Unified Data Associations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect formal works, catalog folders, transfer tasks, resources, follow-up, own shares, update notifications, and delivery choices so existing data is reused instead of repeatedly entered.

**Architecture:** Keep the cloud-auto-save task configuration untouched and add a Binding-owned association table keyed by a controlled task fingerprint plus the full current task key. Expose a read-only work association projection, extend resource prefill and follow-up task selection with exact candidates, and make notification links project from verified catalog shares.

**Tech Stack:** Python 3, SQLite, stdlib HTTP server, React/Vite JSX, existing unittest and isolated Playwright fixtures.

**Spec:** `docs/superpowers/specs/2026-11-11-unified-data-associations-design.md`

## Global Constraints

- Use exact `work_key`, source URL, account, and canonical save path; similar names never silently bind.
- Never write Binding metadata into cloud-auto-save task dictionaries.
- Never return credentials, cookies, tokens, or complete task payloads to the browser.
- Preserve existing resource deletion, share-cache refresh, baseline notification, and dry-run test behavior.
- Every new backend behavior follows TDD: write and observe a failing test before production code.

---

### Task 1: Binding-owned transfer task association store

**Files:**
- Create: `film_share/transfer_links.py`
- Modify: `film_share/web_store.py`
- Modify: `film_share/web_services.py`
- Test: `tests/test_transfer_links.py`

**Interfaces:**
- `TransferLinks(web_path, credentials, task_reader)` stores exact links and resolves current task summaries.
- `TransferLinks.fingerprint(drive, account, shareurl, savepath) -> str` uses only controlled identity fields.
- `TransferLinks.candidates(work_key, resource, tasks, folders, submissions) -> list[dict]` returns exact matches with `match_reason`, `needs_review`, and redacted task fields.
- `TransferLinks.confirm(resource_id, work_key, task, task_key) -> dict` validates the current task and persists one relation.
- `WebApp.work_associations(work_key) -> dict` returns the redacted aggregate projection.

- [ ] **Step 1: Write failing store and candidate tests**

  Cover table creation, one exact source/path candidate, two candidates marked `needs_review`, task key mismatch rejection, and absence of secret task fields in the result.

- [ ] **Step 2: Run `python -m unittest tests.test_transfer_links -v` and verify the new behavior fails**

- [ ] **Step 3: Implement the SQLite table, controlled fingerprint, exact candidate resolution, confirmation validation, and aggregate projection**

- [ ] **Step 4: Run the focused tests and the existing web-store tests**

- [ ] **Step 5: Commit**

  `git add film_share/transfer_links.py film_share/web_store.py film_share/web_services.py tests/test_transfer_links.py && git commit -m "feat: persist unified work task associations"`

### Task 2: Resource prefill and plan reuse existing tasks

**Files:**
- Modify: `film_share/resource_catalog.py`
- Modify: `film_share/resources.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Test: `tests/test_resource_associations.py`

**Interfaces:**
- `registration_prefill(app, title)` adds `work_key`, `source_candidates`, and `associations` while preserving existing fields.
- `WebApp.link_resource_task(payload)` accepts only `resource_id`, `task_index`, and `task_key` and returns the saved association.
- `Resources.plan(..., linked_tasks=())` reports `existing` task summaries and does not create a duplicate draft for a linked task.

- [ ] **Step 1: Add failing tests for unique prefill, ambiguous prefill, link-task version validation, and plan output**

- [ ] **Step 2: Run the focused tests and verify they fail for the missing fields/endpoint**

- [ ] **Step 3: Read the existing engine task/account snapshot once, call the association store, and implement exact prefill/link/plan behavior**

- [ ] **Step 4: Run resource regression tests plus the new tests**

- [ ] **Step 5: Commit**

  `git add film_share/resource_catalog.py film_share/resources.py film_share/web_services.py film_share/web_server.py tests/test_resource_associations.py && git commit -m "feat: reuse linked transfer tasks in resource flows"`

### Task 3: Follow-up selection uses the selected work

**Files:**
- Modify: `film_share/followup.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Modify: `web/src/followup.jsx`
- Test: `tests/test_followup_associations.py`

**Interfaces:**
- `Followups.task_candidates(resource_id)` returns exact candidates and ambiguity state while retaining the existing task list format.
- `GET /api/followups/tasks?resource_id=` includes `selected`, `candidates`, and `needs_review`.
- Registration still validates the current full `task_key`; the UI auto-selects only one exact candidate.

- [ ] **Step 1: Write failing backend tests for one candidate, multiple candidates, and no candidate**

- [ ] **Step 2: Run them and confirm failure**

- [ ] **Step 3: Implement candidate projection and endpoint query compatibility**

- [ ] **Step 4: Update the JSX to select a work once, show provenance, and require explicit choice only for ambiguity**

- [ ] **Step 5: Run follow-up regression tests and the frontend build**

- [ ] **Step 6: Commit**

  `git add film_share/followup.py film_share/web_services.py film_share/web_server.py web/src/followup.jsx tests/test_followup_associations.py && git commit -m "feat: auto match follow-up tasks by work"`

### Task 4: Notifications and message shortcuts use verified work data

**Files:**
- Modify: `film_share/update_notifications.py`
- Modify: `film_share/web_services.py`
- Modify: `film_share/web_server.py`
- Modify: `web/src/update-notifications.jsx`
- Modify: `web/src/pages.jsx`
- Test: `tests/test_notification_associations.py`

**Interfaces:**
- Notification state exposes `verified_links`/`link_source` from catalog cache and own-share proofs.
- `configure` accepts empty URL fields for automatic projection and preserves explicit advanced overrides.
- A work selector in the notification/message UI loads the current formal title, progress, groups, and verified own links without re-entry.

- [ ] **Step 1: Add failing tests for cached-link projection, missing-link fallback, and explicit override preservation**

- [ ] **Step 2: Run the tests and confirm failure**

- [ ] **Step 3: Implement backend projection while preserving baseline and delivery semantics**

- [ ] **Step 4: Update notification and message forms to show read-only linked data with an advanced override**

- [ ] **Step 5: Run notification/message regressions and frontend build**

- [ ] **Step 6: Commit**

  `git add film_share/update_notifications.py film_share/web_services.py film_share/web_server.py web/src/update-notifications.jsx web/src/pages.jsx tests/test_notification_associations.py && git commit -m "feat: project verified work links into notifications"`

### Task 5: Integrated verification and delivery

**Files:**
- Modify: `README.md` (document the linked-data workflow)
- Create: `tests/test_work_associations_api.py`
- Create: `E:/test/outputs/unified-associations-qa-20261111.py`

- [ ] **Step 1: Add an API fixture test covering title → resource → task → follow-up → notification projection**

- [ ] **Step 2: Run focused backend tests, the existing resource/follow-up/notification suites, and the full suite**

- [ ] **Step 3: Build the frontend and run the isolated Playwright fixture without real transfers or messages**

- [ ] **Step 4: Review the complete diff for secret leakage, fuzzy matches, duplicate link creation, and stale task-key handling**

- [ ] **Step 5: Back up the current live static assets and install the verified build**

- [ ] **Step 6: Commit documentation and QA artifacts, push the branch, and verify the remote commit**

  `git add README.md tests/test_work_associations_api.py && git commit -m "docs: document unified work data flow"`

# Xiaohongshu Login Implementation Plan

> **For agentic workers:** Execute task-by-task with read-only independent review; the integration session is the only writer in this worktree.

**Goal:** Configure a persistent XHS login from the web UI, detect expiry every 60 seconds and preserve pending sends while allowing QQ to continue.

**Architecture:** SQLite stores fixed commands and sanitized status, guarded by the existing sender lease. A serial sender-side monitor launches or reuses the dedicated browser and reads only authentication DOM markers. Queue claiming checks fresh status in the lease transaction.

**Tech Stack:** Python unittest/SQLite/Playwright, existing HTTP server, React/Vite.

**Spec:** `docs/superpowers/specs/2026-11-12-xiaohongshu-login-design.md`

## Global Constraints

- Inspection interval 60 seconds; status stale after 150 seconds; page polls every 5 seconds.
- No credentials, account content, instance IDs or local paths in frontend status or logs.
- No real sends, transfers or shares during verification; preserve `unknown` and outbox ordering.
- Browser operations run in the paired desktop agent, outside Docker and the heartbeat thread.

## Task 1: Durable session status and fixed commands

Files: create `film_share/channel_sessions.py`, `tests/test_channel_sessions.py`; integrate `film_share/web_services.py`, `film_share/web_server.py`.

Interface: `XiaohongshuSessions(path, health)` exposes `state()`, `request(action)`, `take(db, owner)`, `finish(db, owner, payload)`, `report(db, owner, payload)`, `can_send(db)`; WebApp owns it as `xiaohongshu`.

- [x] Add tests asserting fresh logged-in reports allow sends, expiry/staleness/new owners stop sends, and malformed reports never store page data.
- [x] Run `python -m unittest tests.test_channel_sessions -v`, observe missing implementation failures, then implement transactional storage with fixed reason strings.
- [x] Add lease-protected agent HTTP routes and CSRF-protected admin login/check routes; verify unauthenticated and old-owner requests are rejected.

## Task 2: Read-only browser probe and serial sender control

Files: create `film_share/xiaohongshu_session.py`, `film_share/sender_channels.py`, `tests/test_xiaohongshu_session.py`; modify `film_share/xiaohongshu_browser.py`, `film_share/sender_transport.py`, `film_share/sender_agent.py`.

Interface: `XiaohongshuSessionProbe(config).check()` returns only `{status, calibrated}`; `open_login()` opens/reuses the fixed dedicated browser. `XiaohongshuMonitor(config_path, config, client).tick()` executes at most one command and a due check between messages.

- [x] Write failing tests for positive/negative/missing/conflicting DOM evidence, no input mutation, command idempotency and stale-port refusal.
- [x] Implement fixed selector checks; disconnect borrowed CDP without closing tabs. Add authenticated client methods for report, take and finish.
- [x] Integrate monitor after durable outbox flush/recovery and before claim; keep periodic inspection out of the heartbeat thread. Verify existing sender tests and local fictional DOM checks.

## Task 3: Gate XHS claims and display pending reasons

Files: modify `film_share/delivery_queue.py`, `film_share/web_services.py`, `film_share/web_server.py`; add `tests/test_xiaohongshu_queue.py`.

- [x] Write failing tests with an earlier pending XHS job and later QQ job; assert paused XHS remains pending/attempts=0 and QQ claims normally.
- [x] Add optional claim predicate inside the current SQLite transaction, including targeted claims; route all web claims through the session guard.
- [x] Test login recovery claims the same job, stale status blocks, disabled targets still cancel, and unknown jobs never requeue.

## Task 4: Configuration UI, documentation and delivery

Files: create `web/src/xiaohongshu-settings.jsx`; modify `web/src/pages.jsx`, `web/src/main.jsx`, `web/src/styles.css` and build output; update README and the XHS handoff guide.

- [x] Add the XHS settings tab, last check, explicit state reasons and fixed login/check buttons; retain the existing five-second feedback popup.
- [x] Poll only sanitized state while this configuration page is active. Show queue waiting reasons without rewriting job results.
- [x] Use a temporary isolated backend/data directory and fictional reports to verify red expiry, recovery, command feedback and absence of console errors. Browser plugin is not listed; use regular Playwright for this validation.
- [x] Run `python -m unittest discover -s tests -v`, optional local browser tests, `python -m compileall -q film_share tests`; in `web/`, run `npm ci`, `npm run build` and available node tests. Run `git diff --check` and inspect changes before commit/push.
- [x] Update the actual deployment only after checking its Git status, processes and ports; do not start a second engine or claim real message jobs. Report any deployment steps still required.

## Validation record

- Full Python regression: 678 tests, OK with 8 optional environment checks skipped.
- Explicit local browser/monitor regression: 16 tests passed, including the dedicated-profile rejection and read-only DOM cases.
- Frontend: dependency install/build and 14 Node tests passed. Isolated UI checks passed at 1440×1000 and 1024×768 with no console errors or horizontal overflow.
- Live dedicated-browser inspection returned logged_in with calibrated configuration; no real message was sent in this feature verification.
- Runtime rollout is verified separately after the feature commit; the local backup contains database snapshots and configuration, not a complete browser/system image.
- Local integrated web rollout retained existing configuration; root and session endpoints returned HTTP 200. A bounded read-only monitor reported logged_in, advanced the persisted check timestamp after the next period, and exited with the queue unchanged.
- Continuous sender startup was rejected by automatic approval review (reported only as blocked by policy). The real sender was not left running; start it manually with the existing `scripts/Run-Sender.ps1` launcher for ongoing monitoring. No logon task was installed.

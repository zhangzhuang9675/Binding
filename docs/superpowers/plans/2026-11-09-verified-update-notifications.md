# Verified update notifications implementation plan

**Goal:** A user supplies a title and transfer source; after the user's own drive has new episodes, the project verifies an owned public share and queues one update per selected group.

**Approved design:** User confirmation on 2026-11-09: source links are for transfer, group links must belong to the user's own drive, initial scan establishes a silent baseline, later verified updates notify preset groups, and pausing stops notifications. Automatic title selection is out of scope.

**Architecture:** Existing Followups events remain the durable evidence of destination changes. OwnShares proves exact account/destination ownership and checks public share content. UpdateNotifications consumes events durably and creates per-target DeliveryQueue jobs transactionally. Existing Windows sender performs desktop sends.

**Constraints:** No source URLs in group messages. Full destination and public listing required. Uncertain writes are not replayed. Baseline, extras, partial reads, and unchanged episodes never notify. A group receives a new episode once across both drives. Pausing cancels unclaimed notifications; deleted or disabled targets cannot be dispatched. Secrets remain local. Tests never access real accounts or send messages.

## Tasks

- [x] Add failing tests and owned-share bridge for Baidu/Quark; implement durable creation reservations, exact directory proof, complete listing and episode/content verification.
- [x] Add failing tests and durable subscriptions/events/batches, transactionally deduplicate queue jobs, merge both drives and retain blocked batches for verification retries.
- [x] Expose authenticated/CSRF-protected configuration, process and state endpoints; start/stop notification worker with the server.
- [x] Add update notification configuration/history UI and make manual resource entry the primary path. Keep automatic selection paused.
- [x] Fix prerequisites covered by new regression tests: per-drive replacement quality, existing confirmed partial-directory continuation, baseline episode evidence.
- [x] Run targeted and full Python tests, production frontend build, static consistency and diff checks. Run a browser fixture through baseline -> confirmed new destination episode -> verified owned share -> queued per-group message -> pause.
- [x] Review all changes and verify no real transfer/share/send occurred. Restart the local bundle with unchanged private data only after checks pass.

## Progress

- Approved design recorded; development branch created without altering the user's existing untracked plan.
- Owned-share bridge, event/queue backend and frontend delegated to separate agents with non-overlapping file ownership.

- Prerequisite regression: six new scenarios first failed, then passed; existing partial directories now register watch at their confirmed original path; known rejected submissions allow explicit retry while unknown stays blocked; baseline events include episode evidence; replacement quality is scoped to current drive and ambiguous resolution is refused. Targeted 48 tests passed.
- Finalized baseline evidence with an explicit complete-target-check flag, avoiding timestamp comparisons during initial/resume scans.
- Isolated browser workflow passed at 1440×1000 and 1024×768: first scan produced zero jobs, verified own-share/new destination episodes produced one job, unchanged rescan produced no duplicate, and pause cancelled the pending job. No browser errors or horizontal overflow. Fixture-only; no real drive or group was accessed.
- Independent review reproduced failed jobs remaining retryable after a work pause or group removal. Two failing tests were added, then cancellation was extended to pending and explicitly failed jobs. Sending/unknown records remain inspectable.
- Full regression exposed temporary Windows access denial while replacing the sender status file. Added bounded retry for Windows sharing/access errors only and three regression tests; repeated the previously failing test 100 times without failure after the fix.
- Final frozen-code verification: 353 Python tests passed in 141.887 seconds; 26-module frontend production build, compileall and diff check passed. See VALIDATION.md for scope and evidence.
- Backed up 12 private configuration/database files locally on E: with SQLite integrity checks, then restarted the existing bundle on 18679. Homepage/static/session returned 200; anonymous transfer/notification APIs returned 401; owned-share capability loaded. At that stage, no real accounts, followups or subscriptions were configured, and no real share/transfer/message was created during that validation. Later native-integration and catalog checks retained one configured account; see VALIDATION.md for the later state.

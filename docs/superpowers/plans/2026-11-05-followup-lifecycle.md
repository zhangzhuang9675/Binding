# Follow-up lifecycle implementation plan

**Goal:** A tracked transfer with an invalid source is checked against verified destination episodes: completed and gap-free transfers are removed from the engine task list and archived; incomplete transfers continue through a replacement-source queue. Provide durable update history and a completed list.

**Architecture:** Private engine bridge exposes authenticated bounded read-only snapshots/source checks plus compare-and-swap task mutation. Binding explicitly registers individual existing engine tasks with work identity and completion evidence, polls tracked tasks, records real destination file additions, and evaluates completion before changing sources. Replacements use exact work/season/drive candidates from collected resources, validate source availability and missing-episode coverage, keep the original destination and restrict transferred files to missing episodes. No raw engine configuration is exposed. A background worker resumes tracked entries after restart; all rows are scoped to the current service identity.

**Limits:** The configured swangpan website currently closes connections. Live swangpan automatic search is not available; the persistent waiting-source queue retries collected candidates and clearly reports when external search results are still needed. Never pretend an online lookup happened. Unknown network/account errors are not confirmed expired shares. No movie/episode completeness inference from highest episode or file count. Metadata completion claims require explicit confirmation before automatic task removal. No drive-file deletion, including during archiving.

## Task 1: Private engine boundary

- Create `integrations/cas_followup_bridge.py` and `tests/test_followup_bridge.py` (one implementer). Root will wire `register_routes(app, env)` into the existing bridge only for bundled deployments.
- GET `/api/binding/followup/snapshot?account_name=&savepath=` → `{success,data:{complete,files:[{fid,name,path,size}],account_name,drive_type}}`; exact account resolution, bounded recursive full pagination, no credentials.
- POST `/api/binding/followup/source` `{account_name,shareurl}` → `{success,data:{state:'available'|'invalid'|'unavailable',complete,files:[{fid,name,path,size}]}}`; no transfer, no leaked share tokens, do not classify account/network errors as invalid shares.
- POST `/api/binding/followup/task` `{expected:<complete engine task>,action:'remove'|'replace',replacement?:{shareurl,pattern}}`; under upstream `_config_lock`, reload current configuration, require exactly one exact matching task (canonical full dict), preserve all unrelated settings/tasks, require DB save success. Replacement preserves account/path, optionally sets update_subdir='(?!)' to prevent whole-subfolder saves, and clears the stale source ban; removal affects task config only. If execution is busy return conflict where detectable.
- Capability flags `followup_management: true`. Test exact account/auth, recursive limits, invalid-vs-transient, CAS mutation conflicts, save failure and unrelated config preservation. Leave vendored upstream source byte-for-byte unchanged.

## Task 2: Tracking and completion

- Root owns `film_share/followup.py`, `film_share/episodes.py`, `tests/test_followup.py`, new CasClient methods, web API wiring, and bundled flag.
- Store tracking registration (resource/work identity, engine task match, target path/account/drive, series completed confirmation, expected total), snapshots, replacement attempts, immutable update/completion events and archived task copy in web SQLite. Unique service+account+path+work; registering cannot create arbitrary remote tasks.
- Poll only explicitly registered tasks. On complete snapshot, establish baseline on first observation, then record added files/episodes with UTC timestamps rendered in Asia/Shanghai. Partial snapshots never replace prior baseline or verify completeness.
- For invalid source: verify confirmed finished series + full coverage 1..N, remove only exact tracked task and archive after remote confirmation. Otherwise find exact-work same-drive collected alternatives, require version compatibility and new missing episodes, replace expected task source and restrict the episode filter, preserve destination. Uncertain writes enter reconciliation state; no blind retries/removal/replacement.
- Tests cover holes, extras, season mismatch, transient failures, completion-before-search, source replacement and existing-episode exclusion, dual-drive independence, restart/dedup, stale config CAS and unknown outcomes.

## Task 3: Web lifecycle pages and validation

- Root owns a new `web/src/followup.jsx`, navigation and styles. Show three views: active/waiting follow-ups, real update history, completed archive. Existing task registration selects a discovered resource and precise engine task; completion confirmation is explicit. Check now and refresh controls must show actual results, not fabricated progress.
- Wire authenticated GET summary and POST register/check plus periodic worker lifecycle. Core preview/resource collector continue to work when engine follow-up capability is absent.
- Add original task registration from resource collection as a link to follow-up management; no automatic real transfer during QA.
- Full tests/build/browser actual task-registration and empty/history/archive rendering, isolated real engine bridge tests, independent review, Docker CI, docs and push. Preserve existing production data/password/18679 and do not exercise real user cloud accounts.

## Progress ledger

- Task 1: implemented; bounded reads, exact CAS mutation, full execution lifecycle guard, fixture and real-engine checks passed
- Task 2: implemented; persistent per-service/per-drive state, gap-free completion, missing-file allowlists, unknown-write reconciliation and regression coverage
- Task 3: implemented; actual browser registration, source handoff, update history, restart retention and completion archive passed on isolated fixtures; full Docker CI passed
- Ruling: reuse this chat's current checkout on a dedicated feature branch; preserve the running user's data and use isolated fixtures for verification.
- Ruling: automatic cleanup applies only to explicitly registered tasks, after destination and completed-series confirmation; unrelated existing engine tasks remain unmanaged.

- Review ruling: use a poll-refreshed exact-filename allowlist for unique missing episodes rather than a permissive future-episode regex. New files enter the allowlist only after inspection; multiple versions of the same missing episode remain unselected. Disable recursive new-directory saving on managed replacements.
- Review ruling: coverage considers parent directories; only flat destination files or explicit matching season folders can prove completeness. Capture one credential tuple per operation, verify identity before reconciliation, and use one service scope for each read/update.
- Review ruling: a shared execution lifecycle lock wraps scheduled export/runtime and manual streaming runtime, closing the pre-Popen registration race without changing vendored upstream code.

- Final validation: 151 tests passed in Windows/Linux Python 3.12 and 3.14 CI; frontend build and actual Docker start/restart checks passed. Evidence: https://github.com/zhangzhuang9675/Binding/actions/runs/42030737015 (implementation commit b0c7da4). Real isolated upstream v0.8.18 persistence, exact replacement/removal, stable login across restart and bridge capability also verified without real cloud transfers.

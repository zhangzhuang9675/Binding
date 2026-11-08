# Integration and reliability implementation plan

> **For agentic workers:** Use test-driven-development for behavior changes and verification-before-completion before reporting results.

**Goal:** Connect resource records to real per-drive transfer execution and remove the known desktop sender, recovery, and operational gaps without reporting unverified features as available.

**Architecture:** Keep the existing Python service, SQLite state, bundled cloud-auto-save v0.8.18, and React frontend. Resource execution reuses the engine contract with durable operation records; the Windows sender remains an interactive-session component with a server lease and explicit health state. Local password recovery invalidates existing sessions without an unauthenticated HTTP reset endpoint.

**Tech Stack:** Python unittest, SQLite, React/Vite, Windows PowerShell.

**Spec:** The user's existing requirements and the project audit in this conversation.

## Constraints

- Preserve source folder names and operate on the explicitly selected accounts.
- Prefer both drives; allow one usable drive and report each independently.
- Existing/ambiguous library matches block duplicate writes until confirmed.
- Never automatically repeat an operation with an unknown external outcome.
- Scheduled series and one-time transfers must use the real engine execution modes.
- QQ actions run through project code; tests do not send real messages.
- Credentials stay local and are excluded from logs, state API responses, and Git.
- Preserve unrelated user files and local state.

## Work items

- [x] Resource execution: failing tests for real submit, per-drive outcomes, idempotency, ambiguous library matches, and one-time versus scheduled engine behavior; implement and run targeted tests.
- [x] HTTP and frontend: authenticated/CSRF-protected submit endpoint, explicit submit action, per-drive status and pending verification; validate frontend build and HTTP integration.
- [x] Sender: proportional/configurable layout, strict target binding, XHS poster rejection, atomic pairing, server lease and heartbeats; regression tests without desktop gestures.
- [x] Operations: secure local password reset with session revocation; interactive Windows login task and restart supervisor; validate with temporary data and fake child process.
- [x] Resource discovery: probe configured source, implement bounded retrieval/parse with explicit challenge/error reporting and no fabricated results; fixture tests and honest live probe.
- [x] Verify complete suite/build, review changes, document new capabilities and remaining real-environment acceptance checks.

## Verified result

2026-11-08: 300 unit/integration tests pass on Windows/Python 3.14.2; production frontend build, compileall and diff checks pass. Actual rendered UI exercised paste, form filling, saving, planning and two-drive submission against a fictional engine. The local bundled service was restarted and verified at port 18679 with Bearer authentication and the existing initialized admin database. No real drive transfers or group messages were sent. See VALIDATION.md for acceptance limits; swangpan returned a security-check page, and daily selection, automatic own-share creation and live XHS/channel/image acceptance remain outstanding.

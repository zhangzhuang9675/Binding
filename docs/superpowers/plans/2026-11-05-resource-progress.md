# Resource progress captured during discovery

**Goal:** Preserve progress evidence when a resource is found, derive a follow-up recommendation, and carry that recommendation into a transfer draft.

**Architecture:** A deterministic parser consumes the resource description supplied by a finder (or pasted into the web page). SQLite stores the original evidence, page URL, exact work identity, share URLs, timestamps and optional corrections. The authenticated API and resource collection page expose evidence and a transfer draft. Search-site access and actual task execution remain separate existing roadmap items; this feature must not claim to search or verify remote files.

**Constraints:** Keep port 18679, existing data and folder names. Accept Baidu/Quark shares; source pages are from swangpan.com. Source labels are claims, not verified completion. Unknown/conflicting evidence cannot silently disable tracking. A complete series with a partial resource still needs follow-up. No background requests or writes to real drives during validation.

- [x] Parser tests: ongoing markers, partial completed series, numeric complete claims, unknown and contradictory counts, negative completion wording, multiple conflicting progress claims, manual corrections, malformed values.
- [x] Persistence/API tests: save/edit/restart, work identity separated by year/season, source evidence retained, safe share validation, authentication/CSRF, and transfer draft preserving original folder name with explicit watch/once/review recommendation.
- [x] Implement `film_share/resource_progress.py` and `film_share/resources.py`; add API routes without expanding existing global state responses with private source text.
- [x] Add resource collection page: paste description, preview extraction, save evidence, edit/correct, view recorded result, generate task draft using configured accounts and original folder name. Mark drafts as drafts and never silently submit tasks.
- [x] Build frontend, validate rendered extraction/save/correction/draft flow, full regression and Docker CI. Update README and push.

## Verification

- 112 local regression tests passed, including 19 progress/persistence/auth/draft tests.
- Real browser flow passed: analyze 8/24 ongoing, save/reload/restart, correct to 24/24 completed, generate single-save draft, restore original evidence and generate scheduled draft with the original folder name. Console errors/warnings: none.
- Independent review found negated progress and negated missing-episode edge cases; both were fixed and reviewed again with regressions.
- Frontend build and Python compilation passed. Docker CI includes resource evidence and account persistence after restart; verify run before delivery.

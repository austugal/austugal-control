# Validation record — 1 December 2026 (version 1.1)

## Executed locally

- **90 Python tests**: the 54 tests listed in the previous record, plus 36 for shift handover. The new tests cover item creation and persistence across a restart, idempotent creation under eight concurrent calls, strict validation, owner eligibility, the status lifecycle, required resolutions, optimistic versions, manager-only reopening, reassignment and history, carry-forward across two handovers, self-acknowledgement refusal, superseded handovers, Crosscheck import, repeated and partial imports, import rollback on storage failure, agent and property boundaries, disabled accounts, behaviour during an emergency pause, audit chain validity, absence of free text in the audit ledger, schema upgrade of an existing database and the five HTTP routes.
- **19 JavaScript unit tests**: the 10 tests listed in the previous record, updated for seven views, plus 9 for the handover view: escaping of item, note and handover text, agent restriction, acknowledgement and reopen controls by role, filters, Crosscheck file parsing, changed-fields-only updates, inactive owners, due-time precision and metric counts. These run in a simulated DOM using Node's VM.
- JavaScript syntax check.

## Browser verification of shift handover

One scripted end-to-end run in headless Chrome against a live local server in demo mode, with the application's content security policy in force:

1. Front desk raised an item from the hotel template with a past due time.
2. Front desk imported a four-row exceptions file produced by Crosscheck from its hotel sample. Four items were created.
3. The same file was imported again. Nothing was created and four rows were reported as skipped.
4. Search and the overdue filter each narrowed the list to one item. The search field kept focus while the list updated.
5. Front desk started work on an item with a note, then handed over five open items. No acknowledge control was offered to the author.
6. Manager acknowledged the handover. Resolving without a resolution was refused in the interface. Resolving with one succeeded and the open count dropped to four.
7. The item history showed creation, the status change, the note and the resolution in order.
8. The concierge agent account saw the restricted message and no items.

No script errors were raised. The only console messages were 401 responses to the browser's automatic `/favicon.ico` request, which the server does not serve.

Screens were also captured at 390 pixels wide and in print media. They were inspected once by eye. This is not a device matrix, an accessibility audit or a cross-browser test. Firefox and Safari were not run.

## Acceptance evidence added in 1.1

| Requirement | Test evidence |
| --- | --- |
| Unresolved items carry forward | A second handover contains the item left open after the first was acknowledged |
| Explicit acknowledgement by someone else | The author's attempt fails with `self_acknowledgement`; another account succeeds once |
| An item cannot be closed silently | Resolving without a resolution fails; the history records who resolved it and how |
| Concurrent edits do not overwrite | A stale item version fails and changes nothing |
| Repeated import creates nothing | Second import of the same rows returns no created items; a resolved exception is not recreated |
| Import is atomic | Injected audit-write failure leaves no items and no history |
| Scoped access | Agent identities receive empty handover state and are refused on every route; another property cannot see or change items |
| Audit carries no free text | Titles, details, notes and booking keys are absent from the exported ledger |
| Existing databases upgrade | A database without handover tables gains them on start and keeps its hotel state |

## Not established in 1.1

Use by two people at the same time on separate devices, notification of the incoming shift, attachment handling, retention and deletion of handover text, and behaviour with more than 500 items per property are not established. The view returns the 500 most recent items and the 400 most recent history rows.

The previous record follows unchanged.

---

# Validation record — 28 October 2026

## Executed locally

- **54 Python tests**: core workflows, real local HTTP API requests, concurrency, replay, persistence, property boundaries, role enforcement, policy updates, expiry, revoked identities, event failure/recovery, audit alteration detection, transaction rollback, account administration and backup restoration.
- **10 JavaScript unit tests**: all six views across four roles, output escaping, role-specific action controls, self-review suppression, request-key generation, stale-response rejection, retry-key retention, session-cache cleanup and currency formatting. These run in a simulated DOM using Node's VM; they do not launch a browser.
- JavaScript syntax check.
- Python module compilation.

The tests create isolated temporary databases and synthetic records. Model provider tests inject a simulated transport and check request/response handling, timeout, incomplete responses and policy rejection. No live model request or live PMS call is counted as passing.

## Browser verification limit

The login page was observed in the provided cloud browser. Further interactive QA was blocked by that environment's browser security policy. No successful browser end-to-end flow, mobile rendering check, screenshot review or accessibility acceptance is claimed. These remain release gates in `RUNBOOK.md`.

## CI

The repository includes a GitHub Actions matrix for Python 3.12/3.13 on Linux and Windows, with Node 22 for frontend tests. The workflow is the reproducible check; local results do not imply an unobserved remote run has passed.

## Acceptance evidence

| Requirement | Test evidence |
| --- | --- |
| Approval is separate from execution | Reservation remains unchanged after approval |
| No self-approval or agent execution | Forbidden operations fail server-side |
| Persistent changes | Restarted store retains committed checkout |
| Exactly one local execution under concurrency | Eight simultaneous calls yield one change and seven replay results |
| Conflicting agents cannot overwrite | Second proposal fails its reservation-version check |
| One suite cannot be assigned twice | Second reservation fails the current occupancy check |
| State is rechecked | Room-readiness change blocks an earlier approved upgrade |
| Superseded policy cannot execute | Fee change invalidates the earlier policy version |
| Pause is reversible | Execution blocked while paused, then succeeds after resume if still valid |
| Atomic local transaction | Injected audit-write failure rolls back the hotel change |
| Event recovery | Deduplication, ordered execution, dead-letter state and corrected event verified |
| Scoped data access | Other-property proposal access fails; agent names and unrelated proposals omitted |
| Authentication lifecycle | Logout, expiry, account disablement and password rotation revoke access |
| Audit integrity | Altered signed record fails chain verification |
| Backup restoration | Restored committed state has a valid matching audit chain |
| Model cannot grant authority | Invalid model action is rejected by deterministic policy |

## Not established

External PMS compatibility, production scalability, hosted availability, commercial product parity, legal/regulatory compliance and resilience to a fully compromised host are not established by these tests. Do not reinterpret a local success as any of those claims.

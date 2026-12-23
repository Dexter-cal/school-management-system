# Bitende UI/UX Audit & Fix Wave — December 2026

A four-agent critique swarm (brutal UI critic, per-role UX flow analyst,
scenario/edge-case auditor, and a bursar persona "Grace") reviewed every screen
of the SPA. ~120 findings were consolidated; the P0/P1 set is fixed here.

## How it was validated

- `python3 manage.py test` — 56/56 pass, `manage.py check` clean.
- Live endpoint smoke tests per role (student, parent, bursar, teacher, admin)
  — including the three bugs the smoke run caught and fixed (missing import,
  wrong model field, student-scoped `mine`).
- Full browser walkthrough (Chromium, desktop + 360px mobile): login, first-run
  tutorial, student dashboard/grades/report cards, parent dashboard and
  announcement feed, bursar payment modal end-to-end (search → amount → save →
  receipt), delete-confirmation guard, ledger filter, zero console errors.

## P0 fixes (were breaking tasks)

| # | Finding | Fix |
|---|---------|-----|
| 1 | Any failed save yanked the user to the login screen mid-task (global `unhandledrejection` handler), destroying typed input (marks, payments) | Handler now flashes a red error toast; login redirect happens only on a real 401/session end |
| 2 | First-login tutorial could never appear (inline `display:none` + Next/Back wired to a no-op function) | Modal opens; Back/Next/Open/Finish all work; "Replay Tutorial" added to Settings |
| 3 | Student dashboard was a permission-error page and students had no way to see grades | New student dashboard (term average, attendance %, fee balance, today's lessons, recent marks) + **My Grades** page + **Report Cards** page; `/students/mine/` now returns the student's own record |
| 4 | Raw JS source rendered as visible text (chat Send button, Mobile Money modal) | Fixed `${svgIcon(...)}` interpolations |
| 5 | Sidebar Logout showed literal "LO"; 6 nav icons (Subjects, Terms, Security, Payroll, Deposits, Gradebook) silently fell back to one generic file icon | `safeIcon('LO')` + six new legacy icon mappings in `icons.js` |
| 6 | Irreversible deletes (student/teacher/class/announcement), payment reversal, password resets, session termination — all with zero confirmation | Styled confirm modal; student/class deletes require typing DELETE; payment reversal requires REVERSE |
| 7 | Bursar could not get back to the dashboard; bursar had no Students link | Bursar nav now has Dashboard + Student Search sections |
| 8 | Search boxes destroyed focus after one character (students, audit logs) | 350 ms debounce with focus + caret restore |
| 9 | Payment search results rendered 8 cells under a 13-column header | One shared compact table renderer (7 columns) used for both initial list and search, with "Showing X of Y" |
| 10 | "Term Assessment Setup" was a fake modal permanently stuck at the bottom of Terms with a dead close button | Dead panel removed; assessment config lives in the Assessment Policy workspace |
| 11 | Dashboard quick-action tiles rendered legacy letter glyphs ("M", "H", "CB"…) | All 20 tiles now use the SVG icon system |

## Feature / UX additions (scenario-driven)

- **Forgot password**: help hint ("No code? Ask the school office...") on the
  reset screen; resend is just pressing the button again.
- **Two-factor login**: the browser `prompt()` is replaced by a proper OTP
  modal with error display and busy state; backend now caps wrong codes at 5
  attempts per pending login.
- **First-time login enforcement**: users with a temporary password are locked
  to a dedicated "Create Your New Password" screen until they change it.
- **Multi-child parents**: child selector already existed for fees; added
  Report Cards + Timetable nav entries, and the backend timetable/class-charge
  scopes now honor guardian links (previously phone-match only, so linked
  guardians saw empty timetables).
- **Parent Announcements**: readable card feed with full body, images, pinned
  ordering, and human dates (was an 80-character-truncated admin table).
- **Report Cards for parents/students**: term picker, summary view (average,
  position, strengths/focus areas, term-over-term trend), PDF download with
  results-hold messaging.
- **Payment desk (bursar)**: "Take a Payment" card with a **Today strip**
  (cash / MTN MoMo / Airtel / bank / count), `+ Record Payment` modal with a
  search-as-you-type student picker showing each student's **balance**, term
  buttons prefilled from the active term, and a success modal with the receipt
  number + **Print Receipt** — no full-page reload.
- **Balances table**: live client-side filter box; per-row Statement PDF.
- **Copy Fees from Previous Term**: one button (atomic, idempotent, audited)
  instead of retyping every class fee each term.
- **Receipt upgrade**: school name from saved branding settings, amount in
  words ("One Hundred Twenty Thousand Shillings Only"), "23 Dec 2025" dates,
  term/class/"Paid For" line, no more `120,000.00` cents.
- **Student History modal**: empty states for marks/attendance/payments tabs,
  plus Statement PDF and Record Payment actions for staff.
- **SMS fee reminder** now confirms the recipient, number and balance before
  sending; **Email All Parents** confirms the class/term batch size.
- **Offline mode**: the badge (previously invisible) now appears when offline
  with a queued-action count and clears on reconnect.
- **Error toasts**: red `flash-error` variant (5.2 s) for failures — failures
  no longer look identical to green success messages.
- **Promotion "Transfer" option**: verified the backend handles it (it was not
  a no-op; audit claim disproved) — left in place.

## Copy / trust fixes

- Humanized every raw enum shown to users: `mtn_momo` → "MTN MoMo",
  `transfer_out` → "Transferred out", bare "1/2/3" → "Term 1/2/3", audit event
  constants, "Account Email (Django)" → "Sign-in Email", "Reset PW" → "Reset
  Password".
- Removed developer/test language from staff screens ("demo seed", "console
  backend in dev").
- Replaced fake stat cards ("Ready", "OK", "PDF", "TT", ISO dates) with real
  numbers (published events, announcements count, active-term indicator).
- XSS hygiene: dashboard event titles and payment rows now escape
  interpolated values.

## CSS / visual

- Restored the never-styled attendance mini-chart (`.mini-bars*`), the
  teacher's-own-lesson timetable highlight (`.tt-mine-cell`), quick-action
  hover/press feedback, `.x`/`.modal-x` close buttons, `--shadow-md`.
- Inverted semantics fixed: Approve is now the primary (filled) button and
  Reject ghost; deposit "Posted" is green, "Open" neutral.
- Dark mode now covers the Communications Studio, student-search dropdown,
  announcement cards and the today strip.
- Contrast, toast overlap on mobile, login-button disabled state, 30px touch
  targets for table buttons, 16px input font on phones (stops iOS zoom).
- 360px mobile: verified zero horizontal overflow on the payments page.

## Known remaining items (deliberate)

- Server-side pagination: DRF still returns full tables; client slices to 60
  rows with visible counts. Real fix is `PAGE_SIZE` + keyset pagination — a
  larger refactor with API-compat implications for all clients.
- Teacher multi-class scope (subject teachers of several classes still see one
  class) needs a real teacher↔class assignment model; flagged for a future
  wave.
- Offline queue replay still lacks idempotency keys (duplicate-write risk on
  flaky networks remains).
- Shared rate-limit cache (Redis/DB) for multi-worker deployments — see
  `docs/SECURITY_AUDIT.md` open items.

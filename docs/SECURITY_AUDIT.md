# Bitende SMS - Security Audit & Fix Report

Date: 2026-12-23
Scope: full codebase audit (OWASP Top 10 + Django-specific) against the swarm
review of `school/` (views.py, models.py, serializers.py, utils.py, templates,
static assets) plus live black-box testing of all 52 route groups across the
admin / teacher / bursar / parent / student roles.

All findings below were **verified in code with line numbers and (where
possible) reproduced live** before fixing. 492 fuzz requests now complete with
**zero unhandled 500s**; the full test suite (56 tests) passes after every fix.

## Critical (fixed)

| ID | Finding | Fix |
|---|---|---|
| SEC-01 | Self-service signup (allauth mounted, `ACCOUNT_ALLOW_SIGNUP` unset) + profile fallback granting `role='admin'` on any user without a profile - full privilege escalation | Least-privilege fallback (`parent`) in `_finalize_login` and `/api/auth/me/` PATCH; `ACCOUNT_ALLOW_SIGNUP=False` |
| SEC-02 | Unauthenticated MTN/Airtel callbacks credited any payment whose user-controlled `reference` matched - fee forgery / self-approval of bank slips | Callback chain: shared secret (`X-Callback-Secret` / `?secret=`, per-credential or `MOBILE_CALLBACK_SECRET`) -> resolve ONLY by provider-generated `gateway_reference` -> method match -> idempotency -> **verify with the provider status API before crediting**; unmatched/rejected callbacks are audited; finance is notified when verification fails |

## High (fixed)

| ID | Finding | Fix |
|---|---|---|
| SEC-03 | `GET /api/marks/` and attendance unscoped for students/parents (IDOR - whole school's results) | Role scoping: students see own rows, parents see guardian-linked children only (`_students_for_parent_user`) |
| SEC-04 | Teachers could `PATCH /api/marks/{id}/` and re-point the mark to another student/subject/term (grade tampering); delete had no ownership check | `perform_update`/`perform_destroy` guards: ownership + protected-field immutability |
| SEC-05 | Stored XSS: announcement/event rich text stored raw, rendered with `innerHTML` in the staff SPA | `validate_title`/`validate_body` sanitization on `AnnouncementSerializer` + `EventSerializer` |

## Medium (fixed)

- **SEC-08**: `APICredentialSerializer` returned `client_secret`/`api_key` to the browser -> now `write_only` with `*_set` boolean indicators.
- **SEC-09**: zero/negative payment amounts accepted in `payment-submissions/proof/` and `mobile-initiate` -> `_parse_positive_amount` validation + `MinValueValidator` on `Payment.amount`.
- **SEC-06 (partial)**: rate limiting is per-process (LocMemCache) and honors client `X-Forwarded-For`; documented - production should configure a shared cache behind a trusted proxy. The per-user lockout remains as backstop.
- **SEC-10 (partial)**: `/media/` is only mounted in DEBUG; production serves it from the proxy unauthenticated. Recommended: authenticated media view or private S3 + pre-signed URLs (follow-up).
- **FT-04/BUG-17**: duplicate teacher phone/email returned IntegrityError 500 -> clear 400 pre-checks.
- **BUG-10**: `email-all-parents` reachable by parents/students and matched guardians by first name -> staff-only + `_guardian_emails_for_student` (guardian links, phone fallback).
- **BUG-11**: `class-analytics` leaked whole-class performance to parents/students -> staff-only gate.

## Low (fixed)

- **SEC-11**: `seed_demo_finance` (published demo passwords) refused when `DEBUG=False` unless `ALLOW_DEMO_SEED_IN_PRODUCTION=True`.
- **SEC-12**: added `.gitignore` (db.sqlite3, debug.log, .env, media, staticfiles).
- **SEC-13**: password-reset privilege parity - only a superuser can reset `superadmin/director/headteacher/dos`.
- OTP codes remain plaintext (SEC-07) - **open item**: hash at rest, add attempt counter on `confirm-2fa`, remove from admin `list_display`.

## Robustness bugs fixed (same wave)

- Parent-credential / registration PDFs crashed on current reportlab (`BytesIO` in `drawImage`) - admission flow was dead on arrival.
- `NameError: date` killed the appointment-letter and registration-form PDFs.
- Attendance % on report cards was `present_days / 100` - now present/marked via `_term_attendance_percentage`.
- Promotion `'withdraw'` wrote an invalid status value; promotions and term-start are now transactional (no half-promoted students / half-generated invoices).
- ID counters and invoice recompute are row-locked (`select_for_update`) against concurrent duplicate IDs / lost updates.
- Student admission validates input (400s instead of 500s), defaults guardian fields, validates photo uploads before the transaction commits.
- Timetable rows are no longer orphaned after deactivation; teachers can scan the attendance QR.
- Fee-reminder logs record real SMS delivery status instead of always `sent`.

## Fuzzing summary (final run)

- 492 requests across 5 roles + anonymous: oversized payloads, null/control
  bytes, unicode + lone surrogates, wrong types (arrays/objects as scalars),
  negative/zero amounts, forged provider callbacks, path-traversal-ish params,
  invalid filters and dates.
- Result: **0 unhandled 5xx** (was 11 on the first run; the 11 were fixed:
  login type-check, boolean filter coercion, student id coercion, missing
  guardian field defaults).

## Deployment notes (Render)

1. Set `MOBILE_CALLBACK_SECRET` (or per-credential `callback_secret`) before
   enabling live MoMo/Airtel collections; the callback URL given to the
   provider must carry the same secret.
2. Run `migrate` - migration 0041 dedupes marks/attendance/fee structures/terms
   before adding the new unique constraints (safe on an existing database).
3. Never run `seed_demo_finance` in production (now guarded).
4. Open follow-ups: shared cache for rate limits, authenticated media serving,
   OTP hashing, `CONN_HEALTH_CHECKS=True` for Postgres connections.

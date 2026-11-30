# GSTR2Tally ↔ Nexus Universal (GSTR001) — handoff

Status: implemented and mock-tested. **No live Nexus request has been made.** Production stays `LEGACY`.

## Behaviour by mode
- `NEXUS_INTEGRATION_MODE=LEGACY` (default): nothing in `nexus_universal` runs on register/login.
- `UNIVERSAL` (+ `NEXUS_UNIVERSAL_ENABLED=true` + credentials): `POST /api/nexus/register/` (after Tally serial check) → Nexus `customers/register` only,
  external id `GSTR-<serial>`. Login → `auth/verify` → `devices/authorize` → `sessions/introspect`, then the usual GSTR session.
- Customer-level safety: a serial that already has a legacy `NexusLink` is never registered in Universal, and a known legacy User ID logs in via legacy
  even when the global mode is UNIVERSAL (decided locally before any call). Password-change tickets pick the system by ticket type.
- Known limit: a legacy customer who has never logged in has no local link, so GSTR cannot tell it is legacy. Do not enable UNIVERSAL for a
  population that includes such customers; use a test deployment or a fresh serial range.

## Environment (backend only)
```
NEXUS_INTEGRATION_MODE=LEGACY
NEXUS_UNIVERSAL_ENABLED=false
NEXUS_UNIVERSAL_BASE_URL=https://saiinfosysmdu.in/api/integrations/v1/
NEXUS_UNIVERSAL_PROJECT_CODE=GSTR001
NEXUS_UNIVERSAL_CLIENT_ID=nxc_867bc2a8b2020b1a
NEXUS_UNIVERSAL_CLIENT_SECRET=<set on server only>
NEXUS_UNIVERSAL_TIMEOUT=15
```
Legacy `NEXUS_*` settings are unchanged.

## Migrations
`python manage.py migrate nexus_universal` (0001–0003; new table only, no existing table altered).

## Retry / sync
`python manage.py universal_retry_failed` every 5 min (`deploy/schedule-universal-retry.ps1` registers it in Task Scheduler).
Claims rows atomically (SENDING), exponential backoff via `next_retry_at` (2^n min, cap 240), max 8 attempts, non-retryable 4xx → PERMANENT_FAILURE
(logged at ERROR and listed by the command), releases stale claims after 10 min, and checks PENDING_REVIEW rows via `licenses/validate`.

## Contract facts (from docs/NEXUS_UNIVERSAL_API_CONTRACT.md)
- No approval callback. Approval is detected by `licenses/validate` (state ACTIVE) or by the customer logging in with the emailed credentials.
- Password change only when `must_change_password` / `PASSWORD_CHANGE_REQUIRED` is returned.
- No signed offline lease; `offline_lease_seconds` (86400) is enforced server-side via `NexusLink.lease_until`.
- Universal User ID is a 9xxxxxxxx id; GSTR keeps the Tally serial from `external_customer_id` for import binding.
- Unconfirmed until the first live response: whether GSTR001 is Tally-required (needs `tally` fields) and the exact 202 body.

## Live acceptance test (isolated backend, fresh DB)
1. Set env above in the test backend only; `migrate`. 2. Register the test customer in the real UI → "Waiting for Admin Approval".
3. Nexus GSTR001 Sync Logs: match `UniversalRegistration.request_id`; exactly one request. 4. Save & Allow; credentials email arrives.
5. Log in (password change only if asked), first device authorizes. 6. Second device → OK/Cancel dialog; OK revokes the first.
7. Expire/suspend the license in Nexus → protected calls stop at the next revalidation (≤60 s). 8. Verify a legacy customer still logs in.

## Rollout / rollback
Deploy code with `LEGACY` + `ENABLED=false` (inert). Enable UNIVERSAL only on a test backend. Rollback = set `NEXUS_INTEGRATION_MODE=LEGACY`
(Universal sessions are rejected on the next revalidation only if their Nexus session ends; revoke them from Nexus if needed) and disable the scheduled task.
EXE: no change needed — it talks to the backend; no secret is in the EXE or frontend. Do not rebuild the EXE until the live test passes.

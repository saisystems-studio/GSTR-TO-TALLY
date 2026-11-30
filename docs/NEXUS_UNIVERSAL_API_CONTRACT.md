# Nexus Universal API Contract (for GSTR2Tally `backend/nexus_universal/`)

Source of truth: `backend/apps/integrations/{urls,views,services,universe,spec}.py` (Nexus, branch `nexus-web`, read 2026-11-28).
Examples are those in `spec.py` (a Nexus test asserts every documented path is routed) plus shapes read directly from `services.py` / `universe.py`.
Nothing is invented; gaps are listed in section 5. No live call was made.

## 0. Common rules

- Base URL: `<host>/nexus/api/integrations/v1/` (route prefix `integrations/v1/`; the `/api/` mount is inferred from the project URL root and matches the GSTR default `https://saiinfosysmdu.in/nexus/api/integrations/v1/`). HTTPS in production.
- Auth (all endpoints, no cookies/JWT): `X-Client-Id`, `X-Client-Secret`, `Content-Type: application/json`. Credentials are per project.
- Every POST body is a JSON **object** and MUST contain `project_code` equal (case-insensitive) to the credentials' project, else 403 `PROJECT_MISMATCH`.
- Rate limit: 300 req/min per client (429 `RATE_LIMITED`).
- Envelope. Success: `{"ok":true,"data":{...},"request_id":"<hex>"}` (HTTP 200, or 201/202 where stated). Error: `{"ok":false,"error":{"code":"...","message":"...", ...extra},"request_id":"..."}`.
- Common errors: 401 `UNAUTHENTICATED`; 403 `INTEGRATION_DISABLED`; 403 `PROJECT_MISMATCH`; 400 `INVALID_JSON`; 422 `VALIDATION_ERROR` (`error.fields = {field:[msgs]}`); 429 `RATE_LIMITED`.
- Timestamps: ISO-8601 UTC (`USE_TZ=True`), e.g. `2026-12-17T09:00:00Z`. There is **no server-time field** in any response (see section 5).
- Licence `state` values: `ACTIVE | EXPIRED | PENDING_APPROVAL | SUSPENDED | CANCELLED | INACTIVE` (INACTIVE = customer deactivated). EXPIRED iff `expires_at <= now` (server clock); `expires_at: null` never expires.
- Licence object (`LIC`, used in several responses):
```json
{"license_id":12,"customer_id":12,"license_type":"TRIAL","state":"ACTIVE","starts_at":"2026-11-17T09:00:00Z","expires_at":"2026-12-17T09:00:00Z","serial_number":"912345678","user_id":"912345678","paid":false}
```
- `license_type`: `TRIAL`; `ONE_YEAR` (Years: calendar-year arithmetic for Universal projects, N years if admin picks more); `LIFETIME` (`expires_at: null`); `CUSTOM` (Universal only: admin-approved N days from `starts_at`). Types are set by Nexus admin only; `customers/update` can never grant a licence.

## 1. Endpoints

Paths relative to the base. All are POST and need the common headers, auth and `project_code`.

### 1. POST `customers/register`
Optional header `Idempotency-Key` (max 100 chars) or body `idempotency_key`.
Required: `external_customer_id` (max 100), `customer_name` (2-150), `email` (valid, lower-cased), `contact_number` (7-15 digits; `+ digits space - ( )` allowed). Optional: `tally` object (Tally-required projects only).
```json
{"project_code":"<CODE>","external_customer_id":"GSTR-1001","customer_name":"Kumar","email":"kumar@example.com","contact_number":"9876543210"}
```
Universal (`license_policy=CALENDAR`) project, HTTP 201, auto TRIAL:
```json
{"ok":true,"data":{"status":"REGISTERED","customer_id":12,"user_id":"912345678","serial_number":"912345678","license_type":"TRIAL","license_state":"ACTIVE","expires_at":"2026-12-17T09:00:00Z","welcome_email":"<mail status>","license_issued":true},"request_id":"..."}
```
(Non-Universal projects return `license_id` too, and `welcome_email` in queued/not_delivered/accepted/failed.) Universal User ID = 9 digits starting with 9. The temporary password is **only emailed**, never returned.
Errors: 422 `VALIDATION_ERROR`; 409 `CUSTOMER_ALREADY_REGISTERED` (extra `customer_id`; legacy path also `license_id`, `serial_number`); 409 `DUPLICATE_EMAIL`; 422 `IDEMPOTENCY_KEY_REUSED`; 503 `SERIAL_EXHAUSTED`; 409 `DUPLICATE_TALLY_SERIAL` (Tally projects).
Tally-required project without verified Tally data: a pending-review response (`license_issued:false`), no licence issued.

### 2. POST `customers/update`
Fields: `external_customer_id`, `event` in `CUSTOMER_UPDATED | EMAIL_CHANGED | CONTACT_UPDATED | CUSTOMER_INACTIVATED | CUSTOMER_REACTIVATED | LICENSE_STATUS_UPDATED`, plus changed fields (`customer_name`, `email`, `contact_number`) or `license_status` (only `SUSPENDED`, or `ACTIVE` to lift a suspension).
```json
{"project_code":"<CODE>","external_customer_id":"GSTR-1001","event":"EMAIL_CHANGED","email":"new@example.com"}
```
200: `{"status":"SYNCED","customer_id":12,"changed":["email"],"license_state":"ACTIVE"}`.
Errors: 422 `VALIDATION_ERROR`, 422 `LICENSE_STATUS_NOT_ALLOWED`, 404 `CUSTOMER_NOT_FOUND`, 409 `DUPLICATE_EMAIL`.

### 3. POST `auth/verify`
Required `user_id`, `password`; optional `device_id`.
```json
{"project_code":"<CODE>","user_id":"912345678","password":"Temp-Pass-1","device_id":"PC-A1B2"}
```
200:
```json
{"ok":true,"data":{"authorized":true,"denial_reason":null,"device_authorized":false,"session_id":null,"verified":true,"customer_id":12,"external_customer_id":"GSTR-1001","user_id":"912345678","name":"Kumar","email":"kumar@example.com","must_change_password":true,"license":{"license_id":12,"customer_id":12,"license_type":"TRIAL","state":"ACTIVE","starts_at":"...","expires_at":"...","serial_number":"912345678","user_id":"912345678","paid":false},"active_devices":0}}
```
Universal projects with a non-ACTIVE licence: **HTTP 403** `LICENSE_EXPIRED | LICENSE_PENDING_APPROVAL | LICENSE_SUSPENDED | LICENSE_CANCELLED | LICENSE_INACTIVE`, extras `license_state`, `authorized:false`, `license`. Legacy projects return 200 with `authorized:false`, `denial_reason`. This endpoint never creates a session.
Errors: 401 `INVALID_CREDENTIALS` (identical for unknown user); 423 `ACCOUNT_LOCKED` (+`retry_after_seconds`; 5 failures = 15 min lock).

### 4. POST `auth/change-password`
`user_id`, `current_password`, `new_password` (>= 8 chars, different from current). 200 `{"changed":true}` (clears `must_change_password`). Errors: 401 `INVALID_CREDENTIALS`, 423 `ACCOUNT_LOCKED`, 422 `VALIDATION_ERROR`.

### 5. POST `licenses/validate`
Identify by `user_id`, else `serial_number`, else `external_customer_id`. 200: LIC object plus `"valid":true,"active_devices":1,"device_limit":1` (`valid` = state ACTIVE). Error 404 `CUSTOMER_NOT_FOUND`. No session needed.

### 6. POST `activation/request`
`user_id` plus (`email` OR `password`). 200: `{"sent_to":"ku***@example.com","expires_in_seconds":900,"email_status":"accepted"}`. The key (9 digits, 15 min, single use, 3 per hour) is emailed, never returned.
Errors: 401, 423, 403 `LICENSE_NOT_ACTIVE`, 429 `RATE_LIMITED`, 502 `EMAIL_FAILED`.
**Universal (CALENDAR) projects: 403 `USE_DEVICE_AUTHORIZE`** - the activation-key flow (6, 7, 8) is disabled; use `devices/authorize` (below).

### 7. POST `activation/verify`
`user_id`, (`email` or `password`), `activation_key`, `device_id` (required, max 120), optional `device_name`.
200: `{"session_token":"nxt_...","session_id":7,"device_id":"PC-A1B2","license":{LIC},"authorization":"ACTIVE","revocation":"..."}`.
409 `TRANSFER_CONFIRMATION_REQUIRED` (another device active), extras: `title`, `message`, `actions[{id,label}]`, `transfer_token` ("nxx_..."), `expires_in_seconds:600`, `active_device_name`.
Errors: 400 `ACTIVATION_KEY_INVALID`; 403 `TRANSFER_DISABLED`; 403 `LICENSE_NOT_ACTIVE`; 422 `VALIDATION_ERROR`; 401/423.

### 8. POST `devices/transfer/confirm`
`user_id`, `transfer_token`, `confirm` (boolean, required).
confirm=true, 200: `{"session_token":"nxt_...","session_id":8,"device_id":"PC-C3D4","license":{LIC},"authorization":"ACTIVE","status":"TRANSFERRED","transferred":true,"revoked_sessions":[7]}`.
confirm=false: `{"status":"CANCELLED","transferred":false,"previous_device_still_authorized":true}`.
Repeat of a completed confirm: `{"status":"ALREADY_TRANSFERRED","transferred":true,"session_id":8,"device_id":"PC-C3D4","authorization":"ACTIVE"}` (token not returned again).
Errors: 400 `INVALID_TRANSFER_TOKEN`; 410 `TRANSFER_EXPIRED` (10 min); 403 `LICENSE_NOT_ACTIVE`; 422 `VALIDATION_ERROR`.

### 9. POST `sessions/introspect`
`session_token`. Always HTTP 200.
Active: `{"active":true,"session_id":7,"device_id":"PC-A1B2","user_id":"912345678","customer_id":12,"license_state":"ACTIVE","expires_at":"2026-12-17T09:00:00Z"}`.
Inactive: `{"active":false,"reason":"unknown_session"}`; or `{"active":false,"reason":"device_transfer|logout|replaced_on_same_device|reactivated_same_device|revoked","revoked_at":"..."}`; or `{"active":false,"reason":"license_expired|license_suspended|license_pending_approval|license_inactive|license_cancelled","license_state":"..."}`.
`expires_at` is the **licence** expiry, not a session expiry.

### 10. POST `sessions/logout` (NOT `auth/logout`)
Route is `integrations/v1/sessions/logout`. GSTR `client.py` maps `logout` to `auth/logout`, which does not exist in Nexus (404). Fix the mapping.
`session_token`. 200 `{"revoked":true,"session_id":7}` (idempotent). 404 `SESSION_NOT_FOUND`.

### 11. POST `usage/events`
`session_token` or `user_id`; `event_type` in `APP_OPEN | LOGIN | HEARTBEAT | LOGOUT | DEVICE_ACTIVATION | DEVICE_TRANSFER`; optional `event_id` (max 100, dedupe key), `occurred_at` (ISO-8601; more than 5 min in the future is clamped to now), `device_id`; or `events:[...]` (1-100).
```json
{"project_code":"<CODE>","session_token":"nxt_...","event_type":"HEARTBEAT","event_id":"evt-0001","occurred_at":"2026-11-17T09:30:00Z"}
```
200 `{"recorded":1,"duplicates":0}`. Errors: 403 `USAGE_TRACKING_DISABLED`; 404 `CUSTOMER_NOT_FOUND`; 422 `VALIDATION_ERROR`.

### Additional endpoint needed for Universal projects: POST `devices/authorize`
Not in the GSTR list, but the only device path for CALENDAR projects (non-Universal: 404 `NOT_AVAILABLE`).
`user_id`, `password`, `device_id` (req), `device_name`, `confirm_transfer` (true / false / omitted).
200: `{"session_token":"nxt_...","session_id":7,"device_id":"PC-OFFICE-01","license":{LIC},"authorization":"ACTIVE","status":"AUTHORIZED","transferred":false,"authorized":true,"offline_lease_seconds":86400,"revoked_sessions":[]}`. Cancel: `{"status":"CANCELLED","transferred":false,"previous_device_still_authorized":true}`.
Errors: 403 `LICENSE_EXPIRED | LICENSE_SUSPENDED | LICENSE_PENDING_APPROVAL | ...` (+`authorized:false`); 403 `PASSWORD_CHANGE_REQUIRED` (change the temporary password first); 409 `TRANSFER_CONFIRMATION_REQUIRED` (extras `title:"Account Already Active on Another System"`, `previous_device`, `buttons`, `authorized:false`); 401/423.
Also available: `GET projects/{project_code}/config` (safe config: `trial_days`, `device_limit`, `transfer_policy`, `default_license_type`, `api_version`; no secrets).

## 2. Idempotency and duplicate registration
- `Idempotency-Key` (header) or `idempotency_key` (body) is stored only on the non-Universal register path (`services.register_customer`): same key + same cleaned body replays the first response with `"idempotent_replay":true`; same key + different body is 422 `IDEMPOTENCY_KEY_REUSED`.
- **Caveat:** on the Universal branch (`views.RegisterView` -> `universe.ingest`) the key is read but not passed on, so protection there is `external_customer_id` uniqueness: 409 `CUSTOMER_ALREADY_REGISTERED` (+`customer_id`), and 409 `DUPLICATE_EMAIL`. Treat 409 `CUSTOMER_ALREADY_REGISTERED` as "already registered" and fetch state with `licenses/validate` using `external_customer_id`.

## 3. Automatic 3-day Trial
- `trial_days` defaults to **3** for newly created projects (`services._create_project`: `setdefault("trial_days", 3)`), range 1-365, per-project; exposed by `GET .../config`.
- Universal register (no Tally requirement, or Tally verified) calls `universe.approve(..., "TRIAL", actor="auto-trial")` immediately: `starts_at = now`, `expires_at = now + trial_days`; response `license_state:"ACTIVE"`, `license_issued:true`.
- Projects with `tally_serial_required` issue nothing until Tally details (`serial` 9 digits, `edition`, `tss_active`, `license_admin`) arrive via `tally/submit`.
- Extending/cancelling a trial and granting Years/Custom/Lifetime are Nexus-admin actions. Whether the GSTR2Tally Universal project is actually set to 3 days must be confirmed in Nexus project settings (not verifiable from code).

## 4. Login authorisation vs device authorisation
- `auth/verify` = identity + licence check only. `authorized` / 403 `LICENSE_*` answer "may this user use the product". It never returns a session; `device_authorized` only says whether the supplied `device_id` already holds an ACTIVE session.
- Device authorisation = `devices/authorize` (Universal), or `activation/request` + `activation/verify` (+ `devices/transfer/confirm`) (legacy). Only these return `session_token`.
- `device_limit` (default 1) and `transfer_policy` (`SELF` | `DISABLED`) are per project. A second device gets 409 `TRANSFER_CONFIRMATION_REQUIRED`; confirming revokes all earlier sessions atomically (`revoked_reason: device_transfer`); cancel changes nothing. The same device re-authorising replaces its own session.
- Session token: `nxt_` + 32 url-safe bytes, stored hashed. **There is no session expiry field or TTL**: a session lives until revoked or the licence stops being ACTIVE. `expires_at` is only ever the licence expiry.
- Server time: evaluated at call time on the Nexus clock; no `server_time` is returned (clients can only use the HTTP `Date` header).

## 5. Missing / unsupported capabilities (do not assume)
1. **No signed offline licence lease.** No signature, JWT, public key or lease document exists. The only offline-related items: `offline_lease_seconds: 86400` (constant `OFFLINE_LEASE_SECONDS`), returned **only by `devices/authorize`** as an advisory number the client must enforce itself; and the note that revocation is learned on the next introspect.
2. No `auth/logout` route (use `sessions/logout`).
3. No server-time field; no session TTL or `session_expires_at`.
4. Idempotency-Key not persisted on the Universal register branch.
5. `sessions/introspect` returns `license_state` + `expires_at` only (no `license_type`); use `licenses/validate` for the type.
6. Universal temporary passwords are emailed only; `activation/request` is disabled for Universal projects.
7. Issuing/rotating credentials is admin-only (`integrations/admin/...`), not part of this API.

## 6. GSTR2Tally configuration status
- Legacy integration in `E:\gstr\backend`: `NEXUS_BASE_URL`, `NEXUS_PRODUCT_ID=gstr2tally`, `NEXUS_PRODUCT_KEY`, event signing (`nexus_auth`, `gst_tally`). Untouched.
- A separate Universal config already exists in `config/settings.py` (parallel, test-only): `NEXUS_UNIVERSAL_ENABLED` (default False), `NEXUS_UNIVERSAL_BASE_URL` (default `https://saiinfosysmdu.in/nexus/api/integrations/v1/`), `NEXUS_UNIVERSAL_PROJECT_CODE`, `NEXUS_UNIVERSAL_CLIENT_ID`, `NEXUS_UNIVERSAL_CLIENT_SECRET`, `NEXUS_UNIVERSAL_TIMEOUT`.
- `E:\gstr\backend\.env` has **no** `NEXUS_UNIVERSAL_*` entries: **no Universal Project Code is set and no Client ID/Secret are configured locally**. The Nexus database was not inspected, so whether a Universal project record exists is unknown. Nexus auto-generates codes from the project name (a "GSTR2Tally" name would give a `GSTR...` prefix); do not assume one.
- A separate test integration is possible: create a new Universal project in Nexus (Project Management -> API Integration), issue its own Client ID/secret (shown once), and set the `NEXUS_UNIVERSAL_*` variables with `NEXUS_UNIVERSAL_ENABLED=True` in a test environment, preferably against a local Nexus first. Do not reuse or rotate legacy credentials.

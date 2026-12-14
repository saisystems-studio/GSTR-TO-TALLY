# Automatic Nexus client-secret sync (Nexus → GSTR push)

## Why a push

Nexus stores only a SHA-256 hash of each client secret (`IntegrationCredential.secret_hash`). The clear secret exists only at the moment Nexus generates it: on project create, on **Rotate credentials**, and when a developer redeems a credential link. GSTR therefore can't pull it later. Nexus has to send it at that moment.

## Protocol v1

- Transport: HTTPS POST to GSTR `…/api/nexus-universal/credentials/sync/`.
- Shared key: `NEXUS_CREDENTIAL_SYNC_KEY` in GSTR, and the env variable named in `key_env` on Nexus. It is a long-lived random value of at least 32 characters and is never the client secret. Two subkeys are derived from it with HKDF-SHA256.
- Integrity: `X-Nexus-Signature: v1=HMAC-SHA256(mac_key, "<timestamp>." + raw body)` and `X-Nexus-Timestamp`. GSTR checks the signature in constant time and allows ±300 s of clock skew.
- Confidentiality: the secret travels only as AES-256-GCM ciphertext. Event id, project, client id, rotation time and timestamp are bound in as associated data. Access logs and proxies never see the secret in clear.
- Replay and ordering: each `event_id` is accepted once (stored in the `CredentialSyncEvent` table). An older `rotated_at` is refused with `STALE_ROTATION`. Re-delivering the same secret is idempotent.
- At rest in GSTR: the secret is Fernet-encrypted in the `UniversalCredential` row. The key is `NEXUS_CREDENTIAL_ENCRYPTION_KEY`, or one derived from `DJANGO_SECRET_KEY` if that is unset.

## GSTR side (`E:\gstr\backend\nexus_universal`)

- `credentials.current()` is the single accessor. It returns the stored credential, falling back to the `.env` values. The result is cached in-process for 5 s, so every worker sees a rotation within seconds without a restart.
- When Nexus answers 401 `UNAUTHENTICATED`/`UNAUTHORIZED`, the client retries with a freshly read credential: first the stored one (cache bypassed), then the previous one within the 10-minute grace window, then `.env`. If all of those fail, the stored row is marked `REJECTED` and the API returns `NEXUS_CREDENTIALS_REJECTED` with a fixed, non-secret message.
- A customer's wrong password (`INVALID_CREDENTIALS`) is never retried.
- `GET /api/nexus-universal/credentials/status/` (staff only) and `manage.py nexus_credentials status` show the source, the last 4 characters, the rotation time and the last error. They never show the secret.
- Masking: a process-wide log-record filter masks `nxs_…` and every known secret value. `UniversalError` messages and bodies are masked the same way.

## Nexus side (this folder; not yet applied to `D:\SaiInfosysNexus`)

1. Copy `credential_push.py` and `test_credential_push.py` to `D:\SaiInfosysNexus\backend\apps\integrations\`.
2. From `D:\SaiInfosysNexus`, run `git apply E:\gstr\deploy\nexus-credential-push\nexus-side.patch`. This hooks the push into **Rotate credentials** and into credential-link redemption. Both responses gain a `sync` object such as `{pushed, code, message}`, which never contains the secret.
3. Add the following to the Nexus server env:
   ```
   INTEGRATION_CREDENTIAL_PUSH={"GSTR001": {"url": "https://saiinfosysmdu.in/gstr2tally/api/nexus-universal/credentials/sync/", "key_env": "GSTR001_CREDENTIAL_SYNC_KEY"}}
   GSTR001_CREDENTIAL_SYNC_KEY=<same value as GSTR's NEXUS_CREDENTIAL_SYNC_KEY>
   ```
   Because GSTR and Nexus run on the same host, `http://127.0.0.1:8000/api/nexus-universal/credentials/sync/` also works and skips the public hop. Plain HTTP is accepted only for localhost.

## One-time setup

1. Run `python manage.py nexus_credentials gen-sync-key` once. Put the value in GSTR `backend\.env` as `NEXUS_CREDENTIAL_SYNC_KEY=` and in the Nexus env as `GSTR001_CREDENTIAL_SYNC_KEY=`.
2. Restart both backends once so the new env value is loaded. This restart is needed for this setup step only, not for later rotations.
3. Rotate GSTR001 in Nexus. The response shows `sync.pushed: true`. GSTR uses the new secret right away.

## How to rotate from now on

Rotate in Nexus (Project → API Integration → Rotate). That is the whole procedure: no `.env` edit and no restart.

If the push fails (`sync.pushed: false`), the secret is still shown once in the Nexus response. Store it in GSTR with:

```
python manage.py nexus_credentials set --client-id nxc_...
```

The command asks for the secret at a hidden prompt, stores it encrypted, and GSTR picks it up within seconds. Do not paste the secret into `.env` or chat.

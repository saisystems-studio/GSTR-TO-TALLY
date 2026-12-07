# Proposal: registration with a user-chosen password, without email or phone

Status: **proposal only**. Nothing in Nexus, the hosted API or the Desktop application implements it.

## Why it needs a Nexus change

`POST customers/register` (see `NEXUS_UNIVERSAL_API_CONTRACT.md`) requires `email` and `contact_number`, accepts no password,
and delivers the temporary password only by email. Password reset also depends on that email. The Desktop application cannot
offer "name, serial, password, confirm password" on its own without inventing contact data, which is ruled out.

The Nexus server source is not part of this repository, so the feasibility of the server-side changes below must be confirmed
by whoever maintains Nexus.

## Proposed backward-compatible change

New per-project setting `password_registration` (default off). Existing projects and clients behave exactly as today.

When it is on, `customers/register` additionally accepts:

| Field | Rule |
|---|---|
| `password` | optional, at least 8 characters, stored hashed, never logged or returned |
| `email`, `contact_number` | optional only when `password` is present and the verified `tally` object is present; stored as null, never as a placeholder |

A registration that sends `password` gets `must_change_password: false`, no temporary-password email, and
`credential_mode: "USER_PASSWORD"` in the response. A registration without `password` follows the current contract.

## Account recovery without email

This is the decision that has to be taken before building anything. Options:

1. **One-time recovery code** shown once after registration; `auth/recover` accepts `user_id`, `recovery_code`, `new_password`
   and issues a new code. Rate limited and locked like login.
2. **Administrator reset** in the Nexus portal after the customer proves ownership.
3. **Optional email later**: the customer adds one after sign-in, which enables the existing forgot-password flow.

Recommended: 1 with 2 as the fallback.

## Required changes by component

| Component | Change |
|---|---|
| Nexus | project setting; nullable email and contact; uniqueness of email ignores null; password on register; recovery endpoint; admin screens tolerate blank contact data |
| Hosted GSTR2Tally API | pass `password` through `nexus/register/`; relax `validate_form` only when the project setting is on; never write the password to the retry outbox in clear text |
| Desktop backend | forward the new fields; do not queue a password registration while offline |
| Desktop UI | show Password and Confirm Password, hide Email and Phone, only when `nexus/config/` reports the setting; keep today's form otherwise |

## Compatibility

* Existing users keep their email, password and forgot-password flow.
* Licensing, device authorisation and transfer are unchanged. The legacy activation-key flow already is disabled for
  Universal projects.
* Older Desktop and web clients keep working because every new field is optional.

## Security notes

A Tally serial number is not a secret. Without email, the protection against someone else claiming a serial is the
Connector-verified TallyPrime read, so password registration must require it and keep `DUPLICATE_TALLY_SERIAL`.

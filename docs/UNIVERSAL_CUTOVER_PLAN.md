# GSTR2Tally → Nexus Universal GSTR001: cutover and rollback

## Nexus dependencies (not built by GSTR; do not invent contracts)
1. Universal forgot/reset password endpoints (until then, UNIVERSAL mode returns 503 `universal_reset_unavailable` for Universal-only serials).
2. Confirmation that `licenses/validate` and `sessions/introspect` reflect admin Edit / Inactivate / Delete / expiry / paid activation / renewal immediately.
3. `licenses/validate` must keep accepting both `external_customer_id` and `serial_number`.
4. Nexus `migrate_tallysl_to_universal` (branch nexus-web) + migration 0010 applied and verified first.

## Cutover order (each step separately approved)
1. Back up Nexus and GSTR databases.
2. Nexus: merge, `migrate`, full test suite green.
3. Nexus: `migrate_tallysl_to_universal --project GSTR001 --product gstr2tally` (dry run, review conflicts), then `--execute`.
4. Verify an existing customer: login with original password, same User ID, exact expiry, activation.
5. GSTR: merge. Keep `NEXUS_UNIVERSAL_LEGACY_SHADOW` OFF (it creates a second trial).
6. GSTR: set `NEXUS_UNIVERSAL_ENABLED=true`, credentials server-side, `NEXUS_INTEGRATION_MODE=UNIVERSAL`; restart backend.
7. Register one real test customer; confirm credentials email, one customer + one licence in GSTR001, no TallyCustomer.

## Rollback
- Set `NEXUS_INTEGRATION_MODE=LEGACY` and restart. Legacy tables were never modified.
- Customers registered AFTER cutover exist only in Nexus Universal. In LEGACY mode they cannot log in. Before rollback, export them
  (Nexus GSTR001 Customer List, serial >= cutover time) and either keep UNIVERSAL for them (`is_legacy_account` already keeps legacy
  users on legacy and others on Universal) or re-create them in legacy manually. Do not delete Universal rows.

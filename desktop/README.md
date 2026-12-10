# GSTR2Tally Desktop

## Build
`powershell -ExecutionPolicy Bypass -File desktop\build-exe.ps1` creates `desktop\release\GSTR2Tally_Setup.exe` and its SHA-256. Needs Python 3.13, Node, Inno Setup 6.

## Current release (not in Git)
Installers are too large for Git and are distributed as a file copy.
- Current release: **1.0.10** (built 2026-12-09), `desktop\release\GSTR2Tally_Setup.exe`, 347,677,152 bytes, SHA-256 `a91ef19e3bf5b38ef81aa7e3eccad46c978509471990cb986967bc000310f20f` (also in `GSTR2Tally_Setup.sha256.txt`). It is the only installer kept; all older installers were deleted.
- Raise `VERSION` in `src\desktop_common.py` before each build; `build-exe.ps1` overwrites `desktop\release\GSTR2Tally_Setup.exe`.

## Install (customer)
Run `GSTR2Tally_Setup.exe`, allow the administrator prompt, wait. Afterwards open **GSTR2Tally Desktop** from the desktop; no further prompts. Sign in once with internet.

## Design
Window (WebView2, else Edge/Chrome/default browser) -> `127.0.0.1:47840` (Windows service, virtual account, started and stopped with the window) -> SQL Server Express, database `GSTR2TallyDesktop`. The existing Connector (unmodified) runs as a second instance on port 47841 that reports only to the local backend; the web Connector keeps port 47831 and its pairing.
Nexus, Sandbox and SMTP keys are not on the customer PC. Registration, sign-in, licence, GSTIN lookup and e-mail go through the existing hosted API, which keeps its own LEGACY/UNIVERSAL mode.

## Offline policy
After an online sign-in: valid for the period Nexus grants (`offline_lease_seconds`, 24 h when none), at most 7 days, never past licence expiry. The entitlement is signed and bound to PC, device and account. Turning the clock back, editing or copying it makes it invalid.

## Data, backup, diagnostics
- Uninstall keeps the database, backups, `C:\ProgramData\GSTR2TallyDesktop` and the Connector pairing.
- Backups: daily (7 rolling, `GSTR2TallyDesktop_day*.bak`) and before every upgrade, in the SQL Server backup folder. Before-upgrade files are not removed automatically.
- Recovery (administrator): `GSTR2TallyBackend.exe restore --file <bak>`; manual backup: `GSTR2TallyBackend.exe backup`.
- Logs: `C:\ProgramData\GSTR2TallyDesktop\logs` (install, service, backend) and `%LOCALAPPDATA%\GSTR2TallyDesktop\launcher.log`.

## Test report (2026-12-02, Windows 11, SQL Server Express already present)
| Area | Result |
|---|---|
| Desktop unit tests | 30 passed |
| End to end on real SQL Server, simulated hosted API and Tally | 23 passed |
| Real install, launch, second launch, close, upgrade while running, uninstall, reinstall | passed |
| Service under its own account; secrets unreadable to a normal user; daily backup | passed |
| Foreign host / foreign origin refused; loopback binding only | passed |
| Development secrets searched in the package | none found |
| Web backend regression (1277 tests) | same 95 failures/errors before and after: existing baseline |
| Web Connector tests | 46 passed |

## Not tested
Clean PC (SQL Server Express and ODBC installation), Windows restart, a real Nexus customer and real e-mail, real TallyPrime detection, master and voucher import, read-back and duplicate prevention, restore command, Windows 10.

## Known limitations
- The entitlement is signed on the PC from the hosted answer (TLS); Nexus/hosted has no signing endpoint, so it is not issuer-signed.
- Nexus treats the browser and the Desktop edition as two devices. Signing in on one asks to transfer the licence from the other.
- Only Nexus accounts can sign in; a first sign-in needs internet. Super Admin stays in the web application.
- Web and Desktop have separate databases: import history is not shared, and import summaries are not uploaded (no hosted API).
- The EXE is not code-signed, so SmartScreen may warn.

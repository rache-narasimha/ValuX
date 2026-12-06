# Changelog

## [1.0.0] - 2026-12-06

Initial production go-live release for ValuX / SLN Property Reports (`https://app.valuxtech.com`).

### Highlights
- **Core Report Workflows & Generation:** General & Agricultural Valuation, Re-Valuation, Estimation (manual & Excel import with retained snapshots), Progress, and Completion workflows with DOCX/PDF generation and Cloudflare R2 artifact storage.
- **Estimation-Linked Valuation & Period Filters:** Optional reference estimation report prefill on General Property Valuation assignments, plus shared `All time` / `Daily` / `Weekly` / `Monthly` / `Yearly` period filters on reference-report pickers and dashboard scope toggle (`All tasks` / `Assigned to me`).
- **Authentication, Access Control & Security:** Mandatory first-login password change, TOTP MFA, recovery codes, verified recovery email, role-based access control (`father` / `employee`), strict CSP/HSTS headers, and separated `auth`/`app` PostgreSQL runtime grants (`valux_app`).
- **Notifications & Digests:** In-app notifications, verified opt-in WhatsApp notifications (`WHATSAPP_REQUIRE_VERIFICATION=true` in production), Mon–Sat morning CEO & employee email digests (`Asia/Kolkata`), plus monthly (1st `08:30 IST`) and annual (Jan 1 `08:30 IST`) executive HTML summaries.
- **Operations & Recovery:** Daily PostgreSQL + off-region R2 backups (`02:00 IST`), automated Sunday isolated-branch `pg_restore` verification drills (`03:30 IST`), and daily Ops Status health emails (`08:30 IST`).
- **Production Baseline:** Schema at business migration `016` (`app.institutions = 16`, clean zero-task launch baseline, live accounts `racheshiva`, `kp_sreekanth`, `lavavkn`).

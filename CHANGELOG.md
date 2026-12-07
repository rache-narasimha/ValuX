# Changelog

## [1.0.7] - 2026-12-07

### Changes
- **Read-Only CEO (`Monitor`) Accounts & Preview-Only Enforcement:** Added auth migration `008_read_only_accounts.sql` (`auth.users.read_only`) and `--read-only` CLI provisioning (`backend/app/auth/cli.py`), surfacing `roleLabel: "Monitor"` and `readOnly: true` for read-only CEO users.
- **Strict Read-Only & Download Restrictions:** Enforced `403` blocks across workflow mutations, task assignment/transfer targets, institution maintenance, report draft writes/deletes, file uploads/removals, completion emails, Excel exports, templates, final report generation, and all file downloads (`/downloads/*`, `/templates/*`, `/api/exports/workbook`, non-preview artifact downloads, `?download=1`) while keeping live and retained inline PDF previews (`preview_pdf` and read-only `/api/*preview` without DB/object-storage writes) active.
- **Documentation & Regression Coverage:** Updated `docs/PRODUCT_RULES.md` (`Father/CEO` terminology standardized to `CEO`, plus documented Read-only CEO `Monitor` rules) and `docs/AUTHENTICATION.md`, extended `tests/test_workflow_access.js`, and added `tests/test_read_only_monitor.py`.

## [1.0.6] - 2026-12-07

### Fixes
- **Revaluation Manual-Entry Detection:** Updated `revaluation_inputs` in `backend/app/reports/service.py` to ignore locked task institution metadata keys (`institution.type`, `bank.name`, `bank.branch`) when determining `revaluationManualEntry`.
- **Regression Suite Isolation & Tooling:** Updated `tests/test_preparation_corrections.py` for locked valuation bank metadata, isolated seeded employees in `tests/test_workflow_digest.py`, and replaced `rg` with standard `grep` in `tests/browser_role_smoke.sh`.

## [1.0.5] - 2026-12-07

### Changes
- **Activation Email Screen Clarity:** Refined `auth.js` and `components.css` with a highlighted invited-email callout (`.auth-email-callout`) and concise bullet box (`.auth-email-purpose`) emphasizing sign-in, password recovery, completed report emails, and work alerts.

## [1.0.4] - 2026-12-07

### Changes
- **Invited-Email 1-Click Activation Confirmation:** Added auth migration `007_invited_email.sql` (`invited_email`, `invited_email_sent_at`), `--email` / `--send-invite` operator CLI support, 1-click confirmation (`useInvited`) on `/api/auth/email` when the temporary password was emailed by the server, plus `"Continue with <email>"` / `"Use a different email address"` confirmation UI in `auth.js`, synchronized `PRODUCT_RULES.md` / `AUTHENTICATION.md`, and regression coverage in `tests/test_auth_flow.py`.

## [1.0.3] - 2026-12-07

### Changes
- **NBFC Directory:** Added `MUTHOOT` (`Muthoot Finance Limited`, `NBFC`, `#b91c1c`) via migration `017_add_muthoot_institution.sql`, backend/frontend institution defaults, and `tests/test_reference_service.py`.
- **Activation Email Clarity:** Updated `auth.js` email verification step (`Confirm your email address` / `Your email address`) to clarify that users should confirm the primary email where their setup credentials were sent (or choose another email if preferred).

## [1.0.2] - 2026-12-06

### Fixes
- **Task-Linked Valuation Pages:** Removed duplicate local `service as report_service` import shadowing inside `page_context_script` in `backend/app/workflow/routes.py` (`UnboundLocalError` on `/valuation/general?task=...` and `/valuation/agricultural?task=...`) and added regression coverage in `tests/test_workflow_routes.py`.

## [1.0.1] - 2026-12-06

### Changes
- **Online Generate Split Menu:** Added a split/dropdown Generate action across General Valuation, Agricultural Valuation, Progress/Completion, and Estimation (including Estimation Review) supporting local downloads (`DOCX`/`XLSX` and `PDF`) and online-only **Generate & Send Email** (Work Note prompt, marks task `Completed`, keeps authoritative `.docx`/`.xlsx` artifact in R2).
- **Completion Email Delivery & Attachment Cap:** Added `backend/app/reports/email_delivery.py` and attachment support in `backend/app/auth/mailer.py` to email active verified CEO (`To`) and employee (`CC`) accounts with a strict `<= 4.5 MB` (`4,500,000` bytes) cap, re-encoding oversized `.docx` embedded raster images cleanly or omitting oversized non-DOCX attachments with a direct ValuX link; added preflight checks and `tests/test_report_email_delivery.py`.

## [1.0.0] - 2026-12-06

Initial production go-live release for ValuX / SLN Property Reports (`https://app.valuxtech.com`).

### Highlights
- **Core Report Workflows & Generation:** General & Agricultural Valuation, Re-Valuation, Estimation (manual & Excel import with retained snapshots), Progress, and Completion workflows with DOCX/PDF generation and Cloudflare R2 artifact storage.
- **Estimation-Linked Valuation & Period Filters:** Optional reference estimation report prefill on General Property Valuation assignments, plus shared `All time` / `Daily` / `Weekly` / `Monthly` / `Yearly` period filters on reference-report pickers and dashboard scope toggle (`All tasks` / `Assigned to me`).
- **Authentication, Access Control & Security:** Mandatory first-login password change, TOTP MFA, recovery codes, verified recovery email, role-based access control (`father` / `employee`), strict CSP/HSTS headers, and separated `auth`/`app` PostgreSQL runtime grants (`valux_app`).
- **Notifications & Digests:** In-app notifications, verified opt-in WhatsApp notifications (`WHATSAPP_REQUIRE_VERIFICATION=true` in production), Mon–Sat morning CEO & employee email digests (`Asia/Kolkata`), plus monthly (1st `08:30 IST`) and annual (Jan 1 `08:30 IST`) executive HTML summaries.
- **Operations & Recovery:** Daily PostgreSQL + off-region R2 backups (`02:00 IST`), automated Sunday isolated-branch `pg_restore` verification drills (`03:30 IST`), and daily Ops Status health emails (`08:30 IST`).
- **Production Baseline:** Schema at business migration `016` (`app.institutions = 16`, clean zero-task launch baseline, live accounts `racheshiva`, `kp_sreekanth`, `lavavkn`).

# ValuX / SLN Property Reports

ValuX provides the authenticated entry point for the SLN workspace used to
manage property-report assignments, prepare valuation and estimation forms,
and generate matching DOCX, PDF, and XLSX reports.

## Project instructions

Before changing this repository, read [`AGENTS.md`](AGENTS.md) and
[`docs/PRODUCT_RULES.md`](docs/PRODUCT_RULES.md). They define the mandatory
scope controls and approved authentication, role, workflow, payment,
dashboard, and report-form boundaries for every Codex task in this project.

## Start the application

Create ignored development configuration once inside `valuation_app/` (or from
its parent directory using matching paths):

```sh
python3 scripts/bootstrap_dev_env.py
npm --prefix frontend/ui ci --ignore-scripts && npm --prefix frontend/ui run build
```

Then start the stack:

```sh
docker compose up --build -d
```

Open <http://127.0.0.1:4180>. The application redirects unauthenticated users
to the ValuX sign-in page. Mailpit's local regression inbox is available
only on the host at <http://127.0.0.1:8026>.

Provision the configured development accounts:

```sh
docker compose exec -T app python -m backend.app.auth.cli seed-dev
```

The ignored `development-credentials.txt` file contains the one-time
development credentials generated on this machine. Delete it after the accounts
have been activated.

Stop the application with:

```sh
docker compose down
```

## Where to look

| Location                        | Purpose                                                                |
| ------------------------------- | ---------------------------------------------------------------------- |
| `backend/server.py`             | Small application entry point                                          |
| `backend/app/valuation/`      | Valuation schemas, calculations, OOXML assembly and media layout       |
| `backend/app/estimation/`     | Estimation workbook generation, presentation rules and cost summaries |
| `backend/app/progress/`       | Linked Progress and Completion DOCX generators                         |
| `backend/app/exports/`        | Typed filter-aware Excel workbook generator (`/api/exports/workbook`)  |
| `backend/app/web/handler.py`  | FastAPI/ASGI adapter, routes, previews, static files and downloads     |
| `backend/app/auth/`           | PostgreSQL authentication, sessions, MFA, email and operator commands  |
| `backend/app/persistence/`    | Business `app`-schema migrations and least-privilege runtime grants    |
| `backend/app/reference/`      | Durable bank/NBFC institution directory                                |
| `backend/app/reports/`        | Durable report drafts, task-scoped media, artifacts and snapshots      |
| `backend/app/workflow/`       | Authoritative tasks, approvals, payments, notifications and digest CLI |
| `backend/app/whatsapp/`       | Verified contacts, twice-daily acknowledgment alerts and webhook handler |
| `backend/app/ops/`            | Backups, R2 media sync, daily ops status report and cleanup CLI        |
| `frontend/pages/auth.html`    | ValuX login and activation shell                                       |
| `frontend/assets/js/pages/auth.js` | Login, MFA, email verification and recovery flow                  |
| `frontend/assets/css/auth.css` | Responsive ValuX authentication presentation                          |
| `frontend/ui/`                | Vite + Vue source building `assets/built/assignment-filters.js`        |
| `frontend/pages/`             | Dashboard, tasks, requests, account, institutions and report HTML      |
| `frontend/pages/institutions.html` | CEO-only bank/NBFC configuration                                  |
| `frontend/assets/js/core/`    | Shared state, shell, access policy and form utilities                  |
| `frontend/assets/js/components/` | Reusable UI, workflow, payment and metrics components               |
| `frontend/assets/js/pages/`   | Page-specific browser controllers                                      |
| `frontend/assets/css/`        | Stable CSS entry points and responsibility-based subfolders            |
| `frontend/README.md`          | Frontend ownership, script-order and CSS-entry-point guide             |
| `resources/general/`          | General-property Word template, form schema and template mapping       |
| `resources/agricultural/`     | Agricultural Word template, form schema and template mapping           |
| `resources/estimation/`       | Approved estimation master workbooks and schema manifest               |
| `tests/`                        | Repeatable generation and document-layout checks                       |
| `outputs/generated_reports/`    | Reports produced by the running application                            |
| `outputs/test_artifacts/`       | DOCX files produced by automated tests                                 |
| `archive/template_development/` | Historical template builders, audits, renders and earlier prototypes   |
| `docs/ARCHITECTURE.md`          | Detailed component map and request flow                                |
| `docs/DEVELOPMENT.md`           | Common development and verification commands                           |
| `docs/AUTHENTICATION.md`        | Account lifecycle, operator commands, email and LAN testing             |

The archive is retained for reference but is not copied into the Docker image and is not used at runtime.

## Runtime behavior

- User accounts, sessions, MFA credentials, recovery codes and authentication
  audit events are durable in PostgreSQL's dedicated `auth` schema. PostgreSQL
  is exposed only on this Mac's loopback interface for pgAdmin access.
- A one-shot migration service connects as the database owner. The web service
  connects as the configured application role (`valux_app` by default), which has DML access to auth data but no schema,
  migration-ledger, database-creation, or role-management privileges.
- Every account is operator-provisioned. Full activation requires a permanent
  password, authenticator enrollment, saved recovery codes and a verified
  recovery email. TOTP is required at every fresh login.
- Workflow tasks, activity history, payments, duplicate protection, completion
  locks and institution configuration are durable in PostgreSQL's separate
  `app` schema and shared across authenticated devices.
- The backend is authoritative for role permissions, workflow transitions and
  optimistic-concurrency checks. Browser `TaskStore`/`InstitutionStore`
  modules are API adapters rather than business-data repositories.
- Appearance preferences and practice-form drafts remain browser-local.
- Task-linked report drafts, report revisions, immutable estimation snapshots
  and file metadata are durable in PostgreSQL. Generated/uploaded file bytes
  and draft media use task-scoped keys in local filesystem storage (development)
  or Cloudflare R2 (`VALUX_REPORT_STORAGE=r2` in Cloud Run) and are served only
  through authenticated task routes.
- Estimated fee is the billable fallback until an agreed fee exists;
  outstanding is always the current billable fee minus receipts.
- Priority due-date limits use calendar days. Payment due date defaults to
  seven calendar days after completion and becomes overdue only while money
  remains outstanding.
- Photographs and route maps in task-linked report drafts survive refresh and
  authenticated session changes; practice-form media remains browser-local.
- Live assignment creation is submitted directly to the authenticated workflow
  API; unfinished assignment input is not retained as browser business data.
- Preview creates a DOCX/XLSX first, renders that exact file to PDF, and reuses
  the same files when finalized; superseded preview PDFs are retired on
  regeneration, completion, cancellation, and weekly cleanup runs.
- Generated/uploaded task reports use authenticated artifact URLs; closure pins
  the latest successful required artifact as the immutable final report while
  reopening requires a fresh replacement before recompletion.
- Filtered assignment lists export as typed Excel workbooks for all active and
  read-only Monitor roles (paying attention to employee `NA` payment rules),
  and the Institution Overview workbook exports for CEO and Monitor accounts.
- Closed and Cancelled payments are read-only. Employees can directly reopen
  their own Completed assignments within 3 working days (Mon–Sat) or submit an
  approval request afterward via **My Requests**. The CEO can reopen any
  Completed task regardless of age and any Closed task within 15 calendar days.
- Read-only Monitor accounts (`roleLabel: "Monitor"`) have full CEO read
  visibility, Excel exports, and read-only downloads of existing files while
  all state mutations, report generation, uploads, draft writes, completion
  emails, and institution edits remain blocked (`403`).

For a deeper explanation, continue with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
For a practical developer map of responsibilities and safe change locations,
read [docs/CODEBASE_GUIDE.md](docs/CODEBASE_GUIDE.md).
For account setup and recovery, read
[docs/AUTHENTICATION.md](docs/AUTHENTICATION.md).

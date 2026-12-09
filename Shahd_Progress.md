# Progress Report — Modules 13, 14 and 15

**Project:** LiverLink  
**Basis:** Current repository implementation and commits authored by Shahd Ayman.

## Module 13 — Billing & Payments

**Progress: Core billing and payment workflows are implemented. External Paymob configuration and end-to-end sandbox verification remain environment-dependent.**

### Implemented functionality

- **Service catalogue:** Services have a code, category, price, active/inactive state and optional standard coding information. Billing staff can manage the catalogue; other permitted users can view services.
- **Invoices:** Staff can create invoices with one or more service line items. The price is copied onto each item when invoiced, so later catalogue price changes do not rewrite an existing invoice. Invoices have unique invoice numbers, due dates and unpaid, partially paid, paid or cancelled states.
- **Automatic charges:** Completing a billable appointment, acquiring a scan or completing transplant surgery can create an invoice automatically. These operations are idempotent, and a billing failure is logged without preventing the clinical action from completing. Cancelled invoices can release imaging charges for rebilling.
- **Desk payments:** Billing staff can record cash or card payments. Invoice locking and validation protect against concurrent overpayment and payments against closed invoices.
- **Online payments:** A patient can pay their own invoice balance through Paymob checkout. A payment remains pending until Paymob reports a result; callbacks are HMAC-verified and safe to process again when the gateway retries. Successful payments update the invoice balance and status.
- **Patient access and receipts:** Patients can view their own invoices, balances and payment history in the portal. Staff can view billing records according to their permissions. PDF receipts are available for succeeded or refunded payments; pending and failed transactions do not receive receipts.

### Technical implementation

- **Data model:** `Service` stores the catalogue; `Invoice` belongs to a patient; `InvoiceItem` stores service, quantity and the invoiced unit-price snapshot; `Payment` stores method, amount, status, receipt number and optional gateway identifiers. Items can reference the originating appointment, imaging order or transplant surgery.
- **Numbering and totals:** Invoice and receipt identifiers use separate database-backed sequence rows, locked inside transactions to prevent concurrent duplicate numbers. Invoice totals are computed from line totals; only succeeded payments count toward paid balance and invoice status.
- **Consistency rules:** Database constraints and serializer validation reject invalid status/category values, negative prices, non-positive quantities, out-of-range payments and line items tied to another patient's appointment or scan. A scan must be acquired and billed with its selected imaging service. A conditional uniqueness constraint prevents multiple current charges for the same scan.
- **Main API routes:** Staff-facing routes include `/api/services/`, `/api/invoices/`, `/api/invoices/<id>/payments/` and `/api/invoices/<id>/cancel/`. Patient self-service uses `/api/invoices/me/`, `/api/invoices/me/<id>/pay-online/` and `/api/payments/me/<id>/receipt/`. Staff and patient routes use separate capabilities and patient ownership checks.
- **Gateway flow:** The backend creates a pending payment and Paymob intention, then redirects the patient's browser to checkout. The server callback and browser return are separate routes; both validate an HMAC-SHA512 signature before applying a result. The gateway order ID is used to match callbacks, with the receipt reference available as a fallback.
- **Failure handling:** Automatic billing runs in a savepoint and logs failures so a missing service or billing exception does not undo appointment completion or surgery status changes. Invoice cancellation and payment recording lock invoice rows to prevent conflicting updates.

**Implementation evidence:** `Backend/apps/billing/` includes models, serializers, API views, automatic billing helpers, Paymob integration and focused tests. The API separates billing staff capabilities from patient self-service access.

**Test coverage present:** `test_auto_invoice.py` exercises appointment-type mapping, no-charge lab visits, idempotency, acquired scan charges, cancellation/rebilling and overpayment locking. `test_paymob.py` mocks the gateway and covers intention creation, HMAC verification, callback retries, pending/failed outcomes, ownership rules and receipt access.

### Entity reference

- **Service:** A priced item in the billable catalogue. Its code is unique; category, coding metadata and active status control selection and use.
- **Invoice:** A patient's bill, with a unique invoice number, issue/due dates, total and payment-derived status. `issued_by` identifies the staff member when created manually; automatic invoices may have no issuer.
- **InvoiceItem:** One service charge on an invoice. It stores quantity, a snapshot of the unit price and calculated line total. Optional links identify the source appointment, acquired imaging order or transplant surgery.
- **Payment:** A desk or online payment against an invoice. Stores amount, method, status, receipt number, payment time and optional gateway transaction/order identifiers. Only succeeded payments count toward the amount paid.
- **InvoiceSequence / ReceiptSequence:** Internal single-row counters used to issue unique invoice (`INV-...`) and receipt (`RCT-...`) numbers safely under concurrent requests. They are implementation entities, not user-facing records.
- **Related entities:** `Patient` is the billed person; `Staff` records who issued an invoice or received a desk payment; `Appointment`, `ImagingOrder` and `Surgery` can identify the clinical event that generated a charge.

### Endpoint reference

All paths below are under `/api/`. Staff routes require the relevant billing capability; patient routes require authentication and restrict access to the signed-in patient's own records.

| Endpoint | Purpose |
|---|---|
| `GET /api/services/` | List/search/filter the service catalogue; available to users with catalogue-view permission. |
| `POST /api/services/` | Create a service; billing managers only. |
| `GET /api/services/<id>/` | Read one service. |
| `PATCH /api/services/<id>/` | Update a service; billing managers only. Services are deactivated rather than deleted. |
| `GET /api/invoices/` | List staff-visible invoices, with optional patient, status and search filters. |
| `POST /api/invoices/` | Create an invoice with a patient, due date and one or more service items. |
| `GET /api/invoices/<id>/` | Read invoice details, line items and payment history; billing staff only. |
| `POST /api/invoices/<id>/cancel/` | Cancel an eligible unpaid invoice; paid or actively-being-paid invoices are rejected. |
| `POST /api/invoices/<id>/payments/` | Record a staff-entered cash/card payment; online method is not accepted here. |
| `GET /api/patients/<id>/invoices/` | Return one patient's invoices and outstanding balance to permitted billing staff. |
| `GET /api/invoices/me/` | Return the signed-in patient's invoices and balance. |
| `GET /api/invoices/me/<id>/` | Return details only if the invoice belongs to the signed-in patient. |
| `POST /api/invoices/me/<id>/pay-online/` | Start Paymob checkout for the patient's remaining balance; returns a checkout URL. |
| `POST /api/payments/paymob/callback/` | Receive Paymob's server callback, verify its HMAC and apply the transaction result. |
| `GET /api/payments/paymob/return/` | Verify Paymob's browser-return signature, apply the result and redirect to the invoice page. |
| `GET /api/payments/<id>/receipt/` | Download a PDF receipt as billing staff for an eligible payment. |
| `GET /api/payments/me/<id>/receipt/` | Download a PDF receipt only for the signed-in patient's own eligible payment. |

## Module 14 — Notifications

**Progress: Notification events, user inbox and configurable email delivery are implemented. Periodic reminder scheduling needs a dependable deployment configuration.**

### Implemented functionality

- **In-app inbox:** Authenticated users can view their own notifications, filter to unread items, mark one notification read or mark all as read. Responses include an unread count and a reference to the related project record where applicable.
- **Clinical and transplant events:** Lab results notify the ordering doctor when the order is complete and notify the patient when results are released. Transplant stage changes notify the recipient, referring doctor and coordinator. Imaging orders and booking changes also notify the patient.
- **Reminders and task alerts:** The reminder logic checks for appointments in the next 24 hours, follow-up visits due within three days and required pending transplant checklist items. Pending-task alerts are limited to once per day per case; duplicate reminders are suppressed.
- **Email channel:** Selected notification types can also be emailed when the user has an email address. Email is queued after the transaction commits, and a separate email-channel record is created on successful delivery. Email failures are logged without removing the in-app notification.
- **Operational fallback:** A `send_reminders` management command supports one-off runs or a repeat loop. Opening the inbox can also trigger a throttled reminder check.

### Technical implementation

- **Notification record:** Each row stores the recipient, notification type, title/message, channel, read state, timestamp and optional `related_type`/`related_id` pair. The related-object key lets the reminder code check whether a user was already alerted about a particular appointment, case or visit.
- **Event boundary:** Other apps call functions in `apps.notifications.events` rather than creating notification rows directly. The event layer accepts the source object, builds recipient-specific messages and invokes the shared `notify()` function. Local imports are used where needed to avoid app import cycles.
- **Transactional email:** Email types are configured in settings. `queue_email()` registers a database `on_commit` callback so a rolled-back clinical transaction does not send an email. Depending on settings, sending is synchronous after commit or delegated to a background thread; only successful delivery adds an email-channel notification row.
- **Reminder rules:** The reminder task queries booked appointments within a 24-hour window, scheduled follow-up visits due within three days and cases in checklist stages with required pending items. Related-object keys suppress duplicate reminders, and pending checklist alerts are limited to once per day per case.
- **Scheduling fallback:** Since Celery is disabled, opening `/api/notifications/me/` invokes a cache-throttled check (15-minute interval). `python manage.py send_reminders` runs one check; `--loop` repeats at the configured reminder interval. Each reminder category runs in its own transaction so an error in one category need not prevent the others.
- **Inbox API:** `GET /api/notifications/me/?unread=true` returns the signed-in user's in-app notifications and unread count. `POST /api/notifications/<id>/read/` and `POST /api/notifications/read-all/` mark only that user's in-app rows as read.


**Implementation evidence:** `Backend/apps/notifications/` contains the notification model, event handlers, email channel, reminder task/command and tests for event routing, duplicate suppression, reminders, inbox access and email behavior.

**Test coverage present:** `Backend/apps/notifications/tests.py` covers result release, critical lab-result messages, transplant stage transitions, reminder windows and deduplication, inbox ownership, email preferences and the Celery-off fallback.

### Entity reference

- **Notification:** A message addressed to one `User`. It stores type, title, body, channel (`in_app` or `email`), read state and sent time. `related_type` plus `related_id` identify the subject record without a hard foreign key, allowing notifications to refer to records from different apps.
- **User:** The recipient account. Inactive users and patients without a portal account are not sent notifications.
- **Related records:** Depending on the event, the reference can point to a lab order, appointment, imaging order, transplant case or follow-up visit. These remain owned by their respective modules; notifications do not duplicate their clinical data.

### Endpoint reference

All paths are under `/api/`; every endpoint is authenticated and scoped to the current user's own in-app notification rows.

| Endpoint | Purpose |
|---|---|
| `GET /api/notifications/me/` | List the current user's in-app notifications and unread count. |
| `GET /api/notifications/me/?unread=true` | Same inbox, filtered to unread notifications. |
| `POST /api/notifications/<id>/read/` | Mark one of the current user's in-app notifications as read. |
| `POST /api/notifications/read-all/` | Mark all unread in-app notifications for the current user as read. |

## Module 15 — Reporting & Analytics

**Progress: Four report areas, date filtering, role-based access and CSV/PDF export are implemented. Imaging and AI analytics remain deferred.**

### Available reports

- **Patient and donor statistics:** Patient counts by diagnosis and category, plus donor applications by status. Repeated diagnoses for one patient are counted distinctly for the diagnosis summary.
- **Financial report:** Successful payments collected by month, billed amounts by service and a list of unpaid or partially paid invoices with outstanding balances. Cancelled invoices and unsuccessful payments are excluded from the relevant totals.
- **Transplant report:** Case counts by stage, committee decision counts and approval rate, referrals by month, and the time from referral to the first completed surgery.
- **System usage report:** Active accounts, users whose most recent login is in the selected period, new accounts, appointment counts by status and a no-show rate.

All available reports accept optional inclusive `date_from` and `date_to` filters. Invalid date formats and reversed date ranges are rejected.

### Access, presentation and exports

- Report endpoints apply role/capability checks: financial reports are limited to billing/admin roles, system usage to administrators, and clinical reports to the relevant clinical/coordinator roles.
- The frontend provides report navigation and table/chart presentation for available reports.
- CSV and PDF downloads use the same report data as the on-screen response. Exports are audit-logged; on-screen report reads are not.

### Technical implementation

- **Shared response contract:** Each report builder returns a common structure containing report key/title, selected period, summary values and named sections. Sections include columns, rows and an optional numeric `chart_column`, allowing the API, frontend tables/charts and exporters to consume the same data.
- **Read-only aggregation:** Reports query existing accounts, registry, EMR, scheduling, billing and transplant models; the reporting app adds no separate analytics tables. Django ORM aggregation performs counts, distinct patient counts, sums and monthly grouping.
- **Calculation rules:** Financial collections use successful payments and payment date; service billing uses invoice-item totals and excludes cancelled invoices. Transplant wait time uses the first completed surgery per case. The no-show rate uses no-shows divided by completed appointments plus no-shows.
- **API routes:** `GET /api/reports/patients/`, `/api/reports/financial/`, `/api/reports/transplant/` and `/api/reports/system-usage/` return JSON by default. Add `date_from`, `date_to` and optionally `export=csv` or `export=pdf` as query parameters.
- **Export implementation:** CSV output includes a UTF-8 BOM for spreadsheet compatibility. PDF output is rendered as landscape A4 tables using ReportLab. Export requests are audit-logged with the report key before the download response is returned.
- **Frontend charting:** The report UI uses the server-supplied section metadata, including `chart_column`, to choose the numeric series to display; unavailable imaging/AI views remain placeholders rather than fabricated data.

**Implementation evidence:** `Backend/apps/reporting/` contains report builders, API views, CSV/PDF exporters and tests. The frontend report screens and charts are under `Frontend/src/pages/Reports/`.

**Test coverage present:** `Backend/apps/reporting/tests.py` includes role-by-role permission checks, date validation, patient/diagnosis counts, financial totals and outstanding balances, transplant approval/wait-time calculations, system-usage metrics, CSV output and audit logging.

### Entity reference

The reporting app is read-only and has no report-specific database tables. It calculates results from these existing entities:

- **Patient:** Patient or donor record; used for registrations, category totals, diagnoses, applications and identity in report rows.
- **Diagnosis:** Clinical diagnosis with an ICD-10 code and diagnosis date; used for distinct patient counts by diagnosis.
- **DonorApplication:** Donor application and its status/submission date; counted in the patient/donor report.
- **Invoice:** Bill, issue date and open/closed status; used to identify unpaid or partly paid balances.
- **InvoiceItem:** Service, quantity and billed line total; used to group billed amounts by service.
- **Service:** Catalogue name/code attached to invoice items; labels the financial service totals.
- **Payment:** Payment amount, status and paid date; successful payments contribute to collected revenue.
- **TransplantCase:** Recipient, referral date and current stage; used for case counts, open cases and referral timing.
- **CommitteeDecision:** Recorded decision and meeting date; used for decision counts and approval-rate calculation.
- **Surgery:** Completion status and time; the first completed surgery for a case is used to calculate referral-to-surgery time.
- **User:** Account role, active state, creation date and `last_login`; used for account and sign-in summaries.
- **Appointment:** Appointment start time and status; used for volume by status and no-show-rate calculations.

### Endpoint reference

All endpoints are `GET` routes under `/api/`. Each returns the common JSON report structure unless an export format is requested. Report access is restricted by role/capability.

| Endpoint | Purpose |
|---|---|
| `GET /api/reports/patients/` | Patient/donor counts by diagnosis and category, plus donor applications by status. |
| `GET /api/reports/financial/` | Collected revenue by month, billed totals by service and unpaid/partly paid invoice balances. |
| `GET /api/reports/transplant/` | Case stages, committee decisions/approval rate, referral counts and time to completed surgery. |
| `GET /api/reports/system-usage/` | Active accounts, latest sign-ins by role, new accounts, appointment statuses and no-show rate. |
 

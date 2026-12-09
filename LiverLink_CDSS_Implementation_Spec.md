# LiverLink: Clinical Decision Support (CDSS) Implementation Spec

**Instructions for Claude Code.** Implement Module 10 (CDSS) of LiverLink and its links to Modules 4, 5, 7, 9, 11 and 14. Work through the phases in section 12 in order, running tests after each one. Follow `Agent.md`: propose a plan and wait for approval, and ask before creating new files.

**Stack actually in the repository:** Django 6 + Django REST Framework, SQLite locally or PostgreSQL (Neon) via `DATABASE_URL`, React 19 + Vite (no chart or UI library). **Not available:** Celery/Redis (switched off), Docker, Orthanc, OHIF. Do not add them for this module.

## 0. Before writing code

1. Inspect the repository and follow its conventions. Current facts:
   - Apps live in `Backend/apps/`. `apps/cdss` and `apps/ai_analysis` exist but are empty.
   - Each app has its own URL prefix (`api/emr/`, `api/transplant/`, `api/radiology/`). CDSS uses `api/cdss/`.
   - Permissions are capabilities in `apps/accounts/rbac.py` (`STAFF_CAPABILITIES`), checked with `HasCapability(...)` and mirrored in `Frontend/src/auth/capabilities.js`.
   - Audit entries go through `apps/accounts/audit.py: audit(request, ...)`. `AuditLog.action` has a fixed list enforced by a check constraint.
   - Notifications are created through functions in `apps/notifications/events.py` that call `notify(...)`. `Notification.type` has a check constraint.
   - Cross-module reactions are **explicit calls from service functions**, not Django signals (e.g. `labs.services.record_result` calls `events.lab_order_resulted`). Background work uses `transaction.on_commit`.
   - Periodic work runs without Celery: a throttled hook (`notifications.tasks`) plus a management command (`send_reminders`).
2. Reuse existing models. The imaging/AI models do not exist yet; see section 3.2 and Phase B.
3. Report the plan and any conflicts with this spec before changing existing models.

## 1. Non-negotiable safety rules

- The CDSS supports the doctor. It never changes a case status, a CaseDonor status, rejects a donor, orders or prescribes anything on its own.
- Use **only radiologist-confirmed** imaging values. Never fall back to `ai_*` fields.
- Missing or unclear input gives `indeterminate`, never a pass.
- Rules are deterministic Python. Do not use an LLM to produce scores or recommendations.
- Every result stores its inputs, thresholds, rule version and time.
- A decided assessment is never edited or deleted. New data creates a new one.
- Patients and donors (`User.role = patient`) have no access to CDSS endpoints or pages.
- The UI shows: "Decision support only. Clinical judgment applies."
- This is a student/prototype system. Rules and thresholds need sign-off by a clinician before any real use.

## 2. Architecture

```
Backend/apps/cdss/
  engine/              # pure Python, NO Django imports, fully unit-testable
    types.py           # input/output dataclasses
    units.py
    meld.py
    milan.py
    donor.py
    abo.py             # single source of the ABO table (transplant imports it)
    afp.py
    labs.py
    interpretation.py  # Phase B
    recommendations.py
    registry.py        # RULESET_VERSION, rule codes, source citations
  services/
    collectors.py      # DB -> input dataclasses
    runner.py          # collect -> evaluate -> persist -> alerts -> notify
    alerts.py          # alert reconciliation
    hooks.py           # the only functions other apps call (see 8.1)
    daily.py           # stale / missing input check
  models.py  serializers.py  views.py  urls.py  admin.py
  management/commands/seed_cdss.py
  management/commands/cdss_check.py
  tests/
```

Flow: a service in another app saves data -> it calls a function in `cdss/services/hooks.py` -> the hook registers `transaction.on_commit(...)` -> runner (synchronous, in-process) -> `CDSSAssessment` + `ClinicalAlert` -> `notifications.events` -> React polls.

A runner failure is logged and must never break the caller's request or roll back its data.

Move the ABO table from `apps/transplant/models.py` into `cdss/engine/abo.py` and have `transplant` import `check_abo_compatibility` from there, so there is one ABO table. Keep the function's behaviour (Rh ignored, `None` when a group is unknown).

Each engine function returns:

```python
@dataclass
class RuleResult:
    rule_code: str          # e.g. "MILAN"
    status: str             # pass | fail | borderline | indeterminate | not_applicable
    values: dict            # computed numbers (unrounded)
    explanation: list[str]  # one plain sentence per criterion
    missing: list[str]      # inputs that were absent or stale
    warnings: list[str]     # e.g. "MELD labs more than 48 h apart"
    source: str             # guideline or "project configuration"
```

## 3. Data model

### 3.1 Existing models the CDSS reads

| Model | Fields used |
|---|---|
| `registry.Patient` | `date_of_birth`, `sex` (`male`/`female`), `blood_group` (with Rh, e.g. `A+`), `height_cm`, `weight_kg`, `mrn`, `category` |
| `labs.LabTest` / `LabOrder` / `LabResult` | `code` (LOINC), `unit`, `normal_max`; `value`, `flag`, `result_time`; `order_date` |
| `emr.MedicalHistory` | `history_type = liver_etiology` |
| `emr.Diagnosis` | ICD-10 code, status |
| `transplant.TransplantCase` | `recipient`, `referred_by`, `coordinator`, `status` |
| `transplant.CaseDonor` | `case`, `donor`, `status`, `abo_compatible` |
| `transplant.ChecklistItem` | `is_required`, `status` (`pending`/`done`/`waived`) |
| `transplant.CommitteeDecision` | linked to the assessments shown (see 3.3) |

Weight and height come from the `Patient` record (its field is documented "Needed for GRWR"). `VitalSigns` weight is not used by the rules.

### 3.2 Upstream imaging models (Phase B, do not exist yet)

Module 7 currently covers imaging orders only, and Module 9 is empty. Create **minimal** versions matching the ER diagram (§4.21 to §4.25 of `LiverLink.md`), with **manual entry by the radiologist**. No DICOM upload, Orthanc, AI model or viewer.

| Model | App | Notes |
|---|---|---|
| `ImagingStudy` | radiology | `study_instance_uid` may be a generated placeholder; `orthanc_id` empty |
| `RadiologyReport` | radiology | ER fields + `macrovascular_invasion`, `extrahepatic_spread` (present / absent / indeterminate) |
| `AIAnalysis` | ai_analysis | `model_version = "manual-entry"`; manual entries are created `completed` with `review_status = pending` until the radiologist accepts them |
| `Lesion` | ai_analysis | ER fields + `counts_as_hcc` (nullable boolean). `ai_diameter_mm` becomes nullable (deviation: no AI) |
| `VolumetryResult` | ai_analysis | ER fields; `confirmed_by` / `confirmed_at` set on confirmation |

Add the two report fields and the per-lesion checkbox to the radiologist's form. Require them before signing a liver CT report for an HCC work-up. Update the ER diagram in `LiverLink.md` for every addition.

### 3.3 CDSS models (ER §4.26 to §4.28, plus additions)

- `CDSSAssessment` (ER): assessment_id, patient, analysis (nullable), case (nullable), assessment_type, meld_score, meld_na_score, milan_status, grwr_percent, remnant_percent, recommendation, decision, decision_reason, decided_by, created_at.
- `ClinicalAlert` (ER): alert_id, patient, assessment (nullable), alert_type, severity, message, status, acknowledged_by, created_at.
- `CDSSThreshold` (ER): threshold_id, rule_name (unique), value, unit, updated_by, updated_at.

Additions (record them in the ER diagram):

| Model | New field | Purpose |
|---|---|---|
| CDSSAssessment | `case_donor` (FK, nullable) | Donor suitability is per CaseDonor; a case can have several donors |
| CDSSAssessment | `input_snapshot`, `results` (JSON) | Traceability, explanations, MELD 3.0 and AFP results |
| CDSSAssessment | `input_hash`, `ruleset_version`, `is_current`, `decided_at` | Idempotency and history |
| ClinicalAlert | `rule_code`, `dedup_key`, `details` (JSON), `acknowledged_at`, `resolved_at` | No duplicate alerts, traceability |
| CDSSThreshold | `updated_by` becomes FK to `accounts.User`, nullable | A superuser without a Staff profile counts as super_admin; seeded rows have no editor |
| transplant.CommitteeDecision | `cdss_assessment_ids` (JSON list) | Assessments shown when the decision was recorded |
| notifications.Notification | new type `clinical_alert` | Update the type check constraint (migration in `notifications`) |

Constraints: at most one `is_current` assessment per (patient, assessment_type) when `case_donor` is null, and one per `case_donor` when it is set. Use two conditional unique constraints, because NULLs are distinct in a unique index.

### 3.4 Enums (aligned with the ER diagram)

| Enum | Values | Change from ER |
|---|---|---|
| assessment_type | `liver_assessment`, `donor_suitability` | none |
| milan_status | `within`, `outside`, `not_applicable`, `indeterminate` | adds `indeterminate` |
| decision | null (= pending), `accepted`, `overridden` | none; no `pending` value |
| alert_type | `abnormal_lab`, `rising_afp`, `criteria_not_met`, `missing_test`, `review_needed` | adds `review_needed` (Phase B) |
| severity | `info`, `warning`, `critical` | none |
| alert status | `open`, `acknowledged`, `resolved` | none |

One `liver_assessment` holds MELD, MELD-Na, Milan and AFP for a patient: MELD and Milan in their columns, MELD 3.0 and AFP in `results`. A high AFP raises `criteria_not_met` with `rule_code = AFP_ABSOLUTE` or `AFP_RELATIVE`; a rising AFP raises `rising_afp`.

A `donor_suitability` assessment has `patient = donor`, `case = case`, `case_donor = case_donor`.

### 3.5 Audit actions (no change to AuditLog)

Map CDSS events to existing actions, with `entity_type` set to the CDSS model label:

| Event | action | entity_type | Extra |
|---|---|---|---|
| Open summary or assessment detail | `view` | `cdss.cdssassessment` | |
| Manual recalculation | `create` | `cdss.cdssassessment` | |
| Accept / override | `status_change` | `cdss.cdssassessment` | `changes`, `reason` |
| Acknowledge alert | `status_change` | `cdss.clinicalalert` | |
| Threshold change | `update` | `cdss.cdssthreshold` | `changes` = old/new value |

Automatic runs are not audited individually; the assessment row itself records when and why it was created.

## 4. Thresholds (seed with `seed_cdss`, editable by super_admin only)

Rule names follow the ER diagram's style.

| rule_name | Default | Unit | Basis |
|---|---|---|---|
| min_grwr | 0.8 | % | Commonly used LDLT minimum |
| min_grwr_borderline | 0.6 | % | Some centres accept 0.6–0.8 in selected recipients |
| min_remnant_pct | 30 | % | Commonly used; some programmes require 35 |
| min_donor_age | 18 | years | Legal adult |
| max_donor_age | 55 | years | ER diagram default; programme-specific |
| max_donor_bmi | 30 | kg/m² | Placeholder; some programmes use stricter limits |
| graft_density_g_per_ml | 1.0 | g/mL | Volume-to-weight assumption |
| afp_absolute_ng_ml | 1000 | ng/mL | AASLD / EASL HCC transplant guidance |
| afp_relative_ng_ml | 400 | ng/mL | Relative limit; verify against the EASL text before sign-off |
| afp_after_downstaging_ng_ml | 500 | ng/mL | AASLD, if AFP was ever above 1000 |
| afp_rise_percent | 20 | % | Project placeholder, not a guideline |
| lab_max_age_days | 30 | days | Project placeholder |
| imaging_max_age_days | 90 | days | Project placeholder |
| meld_high_alert | 15 | points | Project default for referral review |

On update, validate the following, then write old and new values to `AuditLog` and re-run all current assessments:

- every value is positive;
- percentages are at most 100;
- `min_grwr_borderline` < `min_grwr`;
- `min_donor_age` < `max_donor_age`;
- `afp_relative` ≤ `afp_after_downstaging` ≤ `afp_absolute`.

Milan limits and score formulas are fixed in code, not editable.

## 5. Clinical rules and decision logic

### 5.1 Inputs and units

Map labs by `LabTest.code` (LOINC), never by display name:

| Constant | LOINC code | Accepted units (from `LabTest.unit`) |
|---|---|---|
| BILI_T | 1975-2 | mg/dL; µmol/L or umol/L (÷ 17.1) |
| INR | 6301-6 | empty string or `ratio` (unitless) |
| CREAT | 2160-0 | mg/dL; µmol/L or umol/L (÷ 88.4) |
| NA | 2951-2 | mmol/L or mEq/L |
| ALB | 1751-7 | g/dL; g/L (÷ 10) |
| AFP | 1834-1 | ng/mL |
| ALT | 1742-6 | U/L |
| AST | 1920-8 | U/L |

- Any other unit gives `indeterminate` for that input.
- The result time is `LabResult.result_time`, or else `LabOrder.order_date`.
- Take the newest result per test with a non-null value, ignoring cancelled orders. Unreleased results are allowed (clinician view only).
- If the MELD labs are more than 48 hours apart, add a warning.
- A result older than `lab_max_age_days` counts as missing.
- Age is calculated from `Patient.date_of_birth` on the evaluation date.
- `Patient.blood_group` is reduced to ABO (Rh ignored).

### 5.2 MELD (adults, age 18 and over)

```
Floor bilirubin, INR, creatinine at 1.0. Cap creatinine at 4.0.
Dialysis twice in the past 7 days -> creatinine = 4.0.
MELD_i  = 10*(0.957*ln(Cr) + 0.378*ln(Bili) + 1.12*ln(INR)) + 6.43
m       = round(MELD_i, 1)
Na      = clamp(Na, 125, 137)
MELD_Na = m + 1.32*(137-Na) - 0.033*m*(137-Na)   if m > 11 else m
meld_score    = clamp(round(MELD_i), 6, 40)
meld_na_score = clamp(round(MELD_Na), 6, 40)
```

Also compute **MELD 3.0** when albumin is available, and store it in `results`. `female` is 1 when `Patient.sex = female`.

```
Floor bilirubin, INR, creatinine at 1.0. Cap creatinine at 3.0 (dialysis -> 3.0).
Na clamp 125..137. Albumin clamp 1.5..3.5.
MELD3 = 1.33*female + 4.56*ln(Bili) + 0.82*(137-Na) - 0.24*(137-Na)*ln(Bili)
      + 9.09*ln(INR) + 11.14*ln(Cr) + 1.85*(3.5-Alb)
      - 1.83*(3.5-Alb)*ln(Cr) + 6
round, then clamp 6..40
```

Dialysis is not in the data model:

- The clinician can enter it on manual recalculation (`dialysis_twice_past_week: true|false`), and it is stored in the snapshot.
- Automatic runs reuse the last clinician-entered value if it is at most 7 days old. Otherwise they treat it as false and add the warning "dialysis status not recorded".
- Under 18 returns `not_applicable`.

### 5.3 Milan criteria (Phase B for data; engine and tests in Phase A)

Inputs:

- the latest analysis with `analysis_type = liver_lesion`, `status = completed` and `review_status` accepted or edited, within `imaging_max_age_days`;
- its lesions with review status not rejected;
- the study's signed report.

Evaluate in this order:

1. No confirmed analysis or no signed report -> `indeterminate`.
2. Vascular invasion or extrahepatic spread `present` -> `outside`.
3. Among lesions with `counts_as_hcc = true`: more than 3 lesions, one lesion over 50 mm, or 2–3 lesions with any known diameter over 30 mm -> `outside`. Unclassified lesions can only add to the burden, so the result cannot change back to within.
4. Any lesion with `counts_as_hcc` null, or an HCC lesion without `confirmed_diameter_mm` -> `indeterminate`.
5. No HCC lesions -> `not_applicable`.
6. Invasion or spread `indeterminate` or empty -> `indeterminate`.
7. Otherwise -> `within`.

Limits are inclusive (50.0 and 30.0 mm are within). The explanation must list the lesion count, each diameter and segment, and the criterion that failed. Extrahepatic spread is part of Milan although the feature document mentions only vascular invasion.

Until Phase B exists, the collector returns "imaging module not available" in `missing`, and Milan is `indeterminate`.

### 5.4 AFP

Use the same comparison for each limit:

- latest > `afp_absolute` -> critical.
- any earlier value > `afp_absolute` and latest ≥ `afp_after_downstaging` -> critical.
- latest > `afp_relative` -> warning.
- Rising: latest ≥ previous × (1 + rise%/100) AND latest > the test's `normal_max` -> warning.

Show AFP next to the Milan result. It does not change `milan_status`.

### 5.5 Donor suitability (per CaseDonor)

Run for CaseDonors whose status is not `withdrawn`. Recipient weight comes from `case.recipient.weight_kg`.

```
graft_weight_g  = graft_volume_ml * graft_density_g_per_ml
grwr_percent    = graft_weight_g / (recipient_weight_kg * 1000) * 100
remnant_percent = remnant_volume_ml / total_volume_ml * 100
bmi             = weight_kg / (height_m ** 2)
```

| Check | pass | borderline | fail |
|---|---|---|---|
| GRWR | ≥ min_grwr | ≥ borderline and < min | < borderline |
| Remnant % | ≥ min | none | < min |
| Age | within range | none | outside |
| BMI | ≤ max | none | > max |
| ABO | compatible | none | incompatible |

- ABO donor -> allowed recipients: O -> O, A, B, AB; A -> A, AB; B -> B, AB; AB -> AB. Ignore Rh. An ABO `fail` means "incompatible: standard pathway not suitable, team review needed".
- Overall: any fail -> `fail`; else any missing -> `indeterminate`; else any borderline -> `borderline`; else `pass`.
- Compare unrounded values and round only for display.
- Use only volumetry with `confirmed_at` set (Phase B). Until then GRWR and remnant are missing, so the overall result is `indeterminate` unless another check fails.
- Reject volumes that are zero or negative, or where graft + remnant differs from total by more than 2%.

The UI label is "Meets configured volume and basic criteria", not "Suitable donor". Anatomy, steatosis, psychosocial and medical evaluation are outside this check.

### 5.6 Missing tests and abnormal labs

**Missing tests:**

- Covers cases in `referred` or `under_evaluation` (the same stages as `notifications.tasks.CHECKLIST_STAGES`) that have `is_required` checklist items with `status = pending` (`done` and `waived` count as complete). Also covers absent or stale rule inputs.
- `missing_test` alerts are shown in the inbox but **not** sent as notifications, because the existing pending-task reminder already notifies the coordinator daily.

**Abnormal labs:**

- Consider only the newest result of each test, within `lab_max_age_days`.
- `critical` flag -> one critical alert per result. `high`/`low` -> one warning per lab order.
- The alert resolves when a newer result for that test is no longer flagged, or when the result becomes stale.

## 6. Interpreting imaging results in clinical context (Phase B)

`interpretation.py` turns confirmed measurements and patient data into short, templated statements. Each has `code`, `text`, `severity`, `evidence` (record IDs) and `source`.

Gate: `AIAnalysis.status` completed AND `review_status` accepted or edited. Otherwise show only "Imaging result awaiting radiologist review" and raise `review_needed`. A rejected analysis is never interpreted.

Produce:

- Tumour burden: number of HCC lesions, largest diameter, total tumour volume, segments involved.
- Tumour volume as a percentage of confirmed liver volume (descriptive only, no cutoff).
- Change from the previous confirmed study: lesion count, largest diameter, total tumour volume, liver volume. Do not match individual lesions across studies.
- Context: cause of liver disease (`MedicalHistory` with `history_type = liver_etiology`), MELD trend, AFP trend, LI-RADS category as chosen by the radiologist. Never assign LI-RADS automatically.
- Donor CT: graft and remnant volumes related to the recipient's weight.

## 7. Recommendations

A table in `recommendations.py` maps rule outcomes to fixed text. Always phrase as "consider" or "review".

| Condition | Recommendation |
|---|---|
| Milan within | Within Milan criteria. Consider transplant evaluation if clinically appropriate. |
| Milan outside, no invasion or spread | Outside Milan criteria. Consider tumour board review, including downstaging options. |
| Invasion or spread present | Outside criteria due to invasion or spread. Review at multidisciplinary meeting. |
| Milan indeterminate | Cannot assess. Complete: {missing}. |
| AFP above absolute limit | AFP exceeds the transplant threshold. Review before any listing decision. |
| MELD at or above alert value | MELD {score}. Consider hepatology review for transplant referral. |
| Donor pass | Meets configured criteria. Continue full donor evaluation. |
| Donor borderline | Borderline GRWR. Surgical team review required. |
| Donor fail | Does not meet: {criteria}. Review graft type or other donor candidates. |
| Donor indeterminate | Cannot assess. Complete: {missing}. |

## 8. Running, persistence and alerts

### 8.1 Triggers (explicit calls, no signals, no Celery)

Each hook only registers `transaction.on_commit(...)`; the runner then runs synchronously.

| Event | Call site | Re-run |
|---|---|---|
| Lab result saved (manual entry and HL7 both pass through it) | `labs.services.record_result` | liver_assessment, lab alerts |
| Weight, height, blood group, sex or date of birth changed | registry patient update (staff view and `patients/me` PATCH) | liver_assessment; donor_suitability where the patient is a donor or recipient |
| CaseDonor added or status changed | transplant views / services | donor_suitability |
| Checklist item changed, case status changed | transplant views / services | missing_test alerts |
| Analysis review saved, report signed, lesion edited (Phase B) | radiology / ai_analysis services | liver_assessment |
| Volumetry confirmed (Phase B) | ai_analysis services | donor_suitability |
| Threshold changed | cdss threshold view | all current assessments |
| Daily check | `python manage.py cdss_check` (`--loop` repeats), and at most once a day through the existing throttled reminder hook | stale and missing inputs |

### 8.2 Runner

1. Lock the patient row (`select_for_update`; SQLite serialises writers). Collect inputs and compute the `missing` list, including staleness.
2. Hash the snapshot (inputs + missing list + thresholds + `RULESET_VERSION`). Staleness must be in the hash, otherwise the daily check never creates a new assessment.
3. If the hash equals the current assessment's, stop.
4. Otherwise create a new assessment (`decision = null`) and set the old one `is_current = false`.
5. Reconcile alerts by `dedup_key` (patient + rule_code + case_donor or lab order): create new, update changed, resolve cleared.
6. Notify new `warning`/`critical` alerts (not `missing_test`) through a new `events.clinical_alerts_raised(...)`, type `clinical_alert`. Recipients, in order:
   - the case's `referred_by` for an open transplant case, plus `_coordinator_users(case)`;
   - otherwise the staff member of the patient's most recent encounter.

   The message contains only the MRN and "new clinical alert, open LiverLink", never clinical values, because it may be emailed.

Alert life cycle:

- `open` -> `acknowledged` by a user. Acknowledging does not resolve.
- `open` or `acknowledged` -> `resolved` only when the data changes.
- A **critical** alert that resolves before anyone acknowledges it stays visible in the inbox, marked "resolved, not acknowledged", until it is acknowledged (ER rule: critical alerts stay visible until acknowledged).

## 9. Integration with records and profiles

- Link every assessment to the patient, and to the analysis, case and case donor where applicable.
- `GET /api/cdss/patients/{id}/summary/` returns:
  - demographics, category, medical history and diagnoses (ICD-10);
  - latest labs with trends;
  - confirmed imaging, lesions and signed report (Phase B), and volumetry;
  - current assessments, interpretations, active alerts and missing items.

  Use `select_related`/`prefetch_related`.
- Show current assessments and past decisions on the patient's medical record page and the transplant case page.
- Committee review: show the current assessments per donor, and save their IDs in `CommitteeDecision.cdss_assessment_ids` when the decision is recorded.
- Audit as in section 3.5.

## 10. API (all under `/api/cdss/`)

| Method and path | Purpose |
|---|---|
| GET `patients/{id}/summary/` | Summary panel |
| GET `patients/{id}/assessments/` | History |
| POST `patients/{id}/assessments/run/` | Manual recalculation; optional `{dialysis_twice_past_week}` |
| GET `assessments/{id}/` | Detail with inputs and explanations |
| POST `assessments/{id}/decision/` | `{decision, decision_reason}` |
| GET `cases/{id}/donor-comparison/` | Candidate donors side by side |
| GET `alerts/?status=&severity=&alert_type=&patient=` | Alert inbox |
| GET `alerts/count/` | Badge count of open alerts |
| POST `alerts/{id}/acknowledge/` | Acknowledge |
| GET, PATCH `thresholds/` | Admin configuration |
| GET `thresholds/history/` | Change history (from AuditLog) |

Decision rules:

- `decision_reason` is required for `overridden` (ER rule) and optional for `accepted`.
- Only the current assessment can be decided; otherwise the API returns 409.
- A second decision returns 409.

Capabilities, added to `rbac.STAFF_CAPABILITIES` and enforced server-side, with object-level checks in views:

| Capability | Job titles |
|---|---|
| `cdss.view` | hepatologist, transplant_surgeon, radiologist, transplant_coordinator |
| `cdss.run` | hepatologist, transplant_surgeon |
| `cdss.decide` | hepatologist, transplant_surgeon |
| `cdss.acknowledge` | hepatologist, transplant_surgeon |
| `cdss.acknowledge_missing_test` | transplant_coordinator (only alerts with `alert_type = missing_test`) |
| `cdss.thresholds` | super_admin |

billing_admin and patients get none. Super admin gets thresholds only, not clinical CDSS content.

## 11. React UI

Follow the existing design system: `components/ui` (`Panel`, `Badge`, `Alert`, `StatCard`, `Button`, `Feedback`) and `pages/Labs/LabTrendChart.jsx` for trends. Do not add libraries.

- **Medical record / patient page > Decision Support tab:**
  - header with MRN, age, blood group and BMI;
  - active alerts by severity;
  - cards for MELD, Milan, AFP and donor suitability;
  - key labs with trend charts;
  - lesion table and report impression (Phase B);
  - interpretations and recommendations.
- **Each card:**
  - status shown with an icon and text (not colour alone) and the values;
  - a "Why?" expander listing the criteria, inputs with dates, thresholds and source;
  - missing items and the data timestamp.
- **Decision dialog:** Accept or Override (reason required for override); show who decided and when.
- **Transplant case page:** donor comparison table (ABO, GRWR, remnant %, age, BMI, overall).
- **Alert inbox page:** filters, and a count badge in the navigation (`navigation.js`), polled every 60 seconds with a small interval hook.
- **Viewer link:** not available (no OHIF). Show the study reference instead.
- **Admin:** threshold editor with confirmation and change history.
- Handle loading, empty, error, "awaiting radiologist review", "imaging not available" and "indeterminate" states.

## 12. Build order

**Phase A: CDSS without imaging**

1. Models, migrations, enums, `seed_cdss`; ABO table moved to the engine; `clinical_alert` notification type; capabilities in `rbac.py` and `capabilities.js`.
2. Engine modules with unit tests (no database), **including** `milan.py` and the volume part of `donor.py`.
3. Collectors, runner, alert reconciliation, with integration tests.
4. Hooks in labs, registry and transplant; `cdss_check` command; notifications.
5. API and permissions, with tests for every role.
6. React tab, cards, decision dialog, alert inbox, donor comparison (age/BMI/ABO), admin page.
7. Demo seed data and an end-to-end API test.

**Phase B: minimal imaging (manual entry)**

8. `ImagingStudy`, `RadiologyReport`, `AIAnalysis`, `Lesion`, `VolumetryResult` (section 3.2), radiologist entry and review form, signing rules, API, tests.
9. Wire Milan, GRWR/remnant, interpretation and `review_needed` into the collectors and hooks; tests.
10. UI: lesion table, report impression, interpretations, volumes in the donor comparison.

## 13. Required tests

Run with `cd Backend && python manage.py test` (all apps must still pass).

**MELD** (female flag affects MELD 3.0 only):

| Bili, INR, Cr, Na, Alb, sex | MELD | MELD-Na | MELD 3.0 |
|---|---|---|---|
| 4.0, 1.8, 1.9, 130, 2.5, F | 24 | 28 | 30 |
| 0.8, 1.0, 0.7, 140, 4.0, M | 6 | 6 | 6 |
| 30, 6.0, 5.0, 120, 1.0, M | 40 | 40 | 40 |

Also: INR with an empty unit is accepted; bilirubin in µmol/L converts; an unknown unit gives `indeterminate`; under 18 gives `not_applicable`.

**Milan** (invasion and spread absent unless stated):

| Lesion diameters (mm) | Expected |
|---|---|
| [50] | within |
| [50.1] | outside |
| [30, 30, 30] | within |
| [31, 20] | outside |
| [10, 10, 10, 10] | outside |
| [] | not_applicable |
| [20], invasion present | outside |
| [20], spread indeterminate | indeterminate |
| [60] HCC + one unclassified lesion | outside |
| [20] HCC + one unclassified lesion | indeterminate |

**Donor:**

- graft 700 mL, recipient 70 kg -> GRWR 1.00, pass;
- graft 490 mL -> 0.70, borderline;
- graft 400 mL -> 0.57, fail;
- total 1500 and remnant 500 -> 33.3%, pass;
- remnant 420 -> 28%, fail;
- age 55 pass, 56 fail;
- all 16 ABO pairs, plus Rh variants (`A-` donor -> `AB+` recipient compatible);
- no volumetry -> overall `indeterminate`.

**Behaviour:**

- unconfirmed values are never used;
- the same inputs create no duplicate assessment or alert;
- a decided assessment survives recalculation;
- a patient gets 403 on every CDSS endpoint;
- a coordinator cannot acknowledge a non-`missing_test` alert;
- changing a threshold creates a new assessment;
- a runner error does not fail the lab result save;
- the daily check creates a new assessment when a lab becomes stale.

**End to end (API level):** lab results arrive through `record_result` -> (Phase B: radiologist confirms lesions and signs) -> assessment and alerts appear in the summary and inbox -> doctor overrides with a reason -> the audit log shows it.

## 14. Done when

- All six features work on the demo data: guideline-based analysis, defined rules, imaging interpretation (Phase B), recommendations and alerts, EMR integration, website display.
- Every displayed result can be traced to its inputs, rule version and source.
- `python manage.py test` passes, and the frontend tests and build pass.
- A "CDSS" section in the existing `README.md` lists the rules, assumptions, placeholder thresholds and schema changes. The ER diagram in `LiverLink.md` is updated for every addition in section 3.

## 15. Rule sources (record in `registry.py`)

- MELD 3.0: OPTN MELD/PELD calculator guide, https://optn.transplant.hrsa.gov/media/qmsdjqst/meld-peld-calculator-user-guide.pdf
- AASLD HCC guidance (2023): https://journals.lww.com/hep/fulltext/10.1097/hep.0000000000000466
- EASL HCC guideline: https://www.journal-of-hepatology.eu/article/S0168-8278(24)02508-X/fulltext
- AASLD/AST adult liver transplant evaluation: https://pmc.ncbi.nlm.nih.gov/articles/PMC13070310/
- Graft size (GRWR, remnant): https://aasld.org/liver-fellow-network/core-series/clinical-pearls/how-much-liver-enough

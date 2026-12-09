"""CDSS business logic: collect the patient's data, run the rules (rules.py), save the results."""
from django.db import transaction
from django.utils import timezone

from apps.labs.models import LabOrder, LabResult

from . import rules
from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert

# LOINC codes of the lab tests the rules read (seeded by labs/management/commands/seed_lab_tests.py).
BILIRUBIN, INR, CREATININE, SODIUM, AFP = '1975-2', '6301-6', '2160-0', '2951-2', '1834-1'
MELD_TESTS = {BILIRUBIN: 'Total bilirubin', INR: 'INR', CREATININE: 'Creatinine'}

ACTIVE_ALERT_STATUSES = (ClinicalAlert.Status.OPEN, ClinicalAlert.Status.ACKNOWLEDGED)


class CDSSError(Exception):
    """A rule violation that should be reported to the caller as a 400."""


def threshold(rule_name):
    row = CDSSThreshold.objects.filter(rule_name=rule_name).first()
    if row is None:
        raise CDSSError(f'The CDSS threshold "{rule_name}" is not set. Ask an admin to add it.')
    return float(row.value)


def _results(patient):
    """The patient's lab results that have a value, newest first (cancelled orders excluded)."""
    return (LabResult.objects.select_related('lab_test')
            .filter(lab_order__patient=patient, value__isnull=False)
            .exclude(lab_order__status=LabOrder.Status.CANCELLED)
            .order_by('-result_time', '-id'))


def _latest_per_test(results):
    latest = {}
    for r in results:
        latest.setdefault(r.lab_test.code, r)
    return latest


def _pending_checklist_tests(patient):
    """Required lab tests still pending in the patient's open transplant cases."""
    from apps.transplant.models import ChecklistItem, TransplantCase

    items = (ChecklistItem.objects
             .filter(patient=patient, item_type=ChecklistItem.ItemType.LAB_TEST,
                     status=ChecklistItem.Status.PENDING, is_required=True)
             .exclude(case__status=TransplantCase.Status.CLOSED)
             .order_by('item_name'))
    return list(dict.fromkeys(i.item_name for i in items))  # unique names, keep order


@transaction.atomic
def run_assessment(patient, staff, on_dialysis=False):
    """Run the lab-based liver assessment: MELD, MELD-Na and the alerts. Returns the saved assessment."""
    results = list(_results(patient))
    latest = _latest_per_test(results)

    # Scores
    missing = [name for code, name in MELD_TESTS.items() if code not in latest]
    meld_score = meld_na_score = None
    if not missing:
        args = (latest[BILIRUBIN].value, latest[INR].value, latest[CREATININE].value)
        meld_score = rules.meld(*args, on_dialysis=on_dialysis)
        if SODIUM in latest:
            meld_na_score = rules.meld_na(*args, latest[SODIUM].value, on_dialysis=on_dialysis)

    # Alerts
    alerts = rules.lab_alerts([
        {'name': r.lab_test.name, 'value': float(r.value), 'unit': r.lab_test.unit, 'flag': r.flag}
        for r in latest.values()
    ])
    afp_oldest_first = [r.value for r in reversed(results) if r.lab_test.code == AFP]
    alerts += rules.afp_alerts(afp_oldest_first, threshold('afp_rise'), threshold('afp_critical'))
    alerts += rules.missing_test_alerts(missing, _pending_checklist_tests(patient))

    assessment = CDSSAssessment.objects.create(
        patient=patient,
        assessment_type=CDSSAssessment.AssessmentType.LIVER_ASSESSMENT,
        meld_score=meld_score,
        meld_na_score=meld_na_score,
        milan_status='',  # needs confirmed lesions (imaging steps)
        recommendation=rules.recommendation(meld_score, meld_na_score, threshold('meld_referral'), alerts),
        on_dialysis=on_dialysis,
        inputs={code: {'test': r.lab_test.name, 'value': float(r.value), 'unit': r.lab_test.unit,
                       'flag': r.flag, 'result_time': r.result_time.isoformat() if r.result_time else None}
                for code, r in latest.items() if code in (BILIRUBIN, INR, CREATININE, SODIUM, AFP)},
        run_by=staff,
    )
    _save_alerts(patient, assessment, alerts)
    return assessment


def _save_alerts(patient, assessment, alerts):
    """Create the alerts, skipping any that is already open or acknowledged (no duplicates on re-runs)."""
    active = set(ClinicalAlert.objects.filter(patient=patient, status__in=ACTIVE_ALERT_STATUSES)
                 .values_list('alert_type', 'message'))
    for a in alerts:
        if (a['alert_type'], a['message']) in active:
            continue
        ClinicalAlert.objects.create(patient=patient, assessment=assessment, **a)
        active.add((a['alert_type'], a['message']))


@transaction.atomic
def decide(assessment, staff, decision, reason=''):
    """The doctor accepts or overrides the suggestion. A reason is required to override."""
    if assessment.decision:
        raise CDSSError('A decision was already recorded for this assessment.')
    reason = (reason or '').strip()
    if decision == CDSSAssessment.Decision.OVERRIDDEN and not reason:
        raise CDSSError('A reason is required when overriding the suggestion.')
    assessment.decision = decision
    assessment.decision_reason = reason
    assessment.decided_by = staff
    assessment.decided_at = timezone.now()
    assessment.save(update_fields=['decision', 'decision_reason', 'decided_by', 'decided_at'])
    return assessment


def acknowledge_alert(alert, staff):
    if alert.status != ClinicalAlert.Status.OPEN:
        raise CDSSError('Only open alerts can be acknowledged.')
    alert.status = ClinicalAlert.Status.ACKNOWLEDGED
    alert.acknowledged_by = staff
    alert.save(update_fields=['status', 'acknowledged_by'])
    return alert


def resolve_alert(alert, staff):
    if alert.status == ClinicalAlert.Status.RESOLVED:
        raise CDSSError('This alert is already resolved.')
    alert.status = ClinicalAlert.Status.RESOLVED
    if alert.acknowledged_by_id is None:
        alert.acknowledged_by = staff
    alert.save(update_fields=['status', 'acknowledged_by'])
    return alert


def update_threshold(row, staff, value):
    old = row.value
    row.value = value
    row.updated_by = staff
    row.updated_at = timezone.now()
    row.save(update_fields=['value', 'updated_by', 'updated_at'])
    return old

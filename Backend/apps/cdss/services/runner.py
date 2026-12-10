"""
Run the rules for one patient or one case donor: collect -> evaluate -> save -> alerts -> notify.

A run whose inputs, thresholds, rule version and results are unchanged creates nothing. Otherwise a new
assessment becomes current (decision pending) and the previous one stays, unchanged, as history.
The runner never changes a case, a donor or any order: it only writes CDSS rows and notifications.
"""
import hashlib
import json
from decimal import Decimal

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.registry.models import Patient
from apps.transplant.models import CaseDonor

from ..engine import recommendations, units
from ..engine.afp import evaluate_afp
from ..engine.donor import evaluate_donor
from ..engine.labs import evaluate_abnormal, evaluate_checklist, resolve
from ..engine.meld import evaluate_meld
from ..engine.milan import evaluate_milan
from ..engine.registry import RULESET_VERSION
from ..models import CDSSAssessment
from . import alerts, collectors

T = CDSSAssessment.AssessmentType
MELD_CODES = (units.BILI_T, units.INR, units.CREAT, units.NA, units.ALB)


def evaluate_liver(inputs, th, now):
    """Rule results of a liver assessment, keyed by rule code. Pure: no database access."""
    labs = {code: resolve(inputs['history'], code, now, th['lab_max_age_days']) for code in MELD_CODES}
    meld = evaluate_meld(age=inputs['age'], female=inputs['female'], labs=labs, dialysis=inputs['dialysis'],
                         alert_value=th['meld_high_alert'])
    return {
        'MELD': meld,
        'MILAN': evaluate_milan(inputs['milan']),
        'AFP': evaluate_afp(inputs['history'].get(units.AFP, []), inputs['afp_normal_max'], th, now),
        'ABNORMAL_LAB': evaluate_abnormal(inputs['latest_abnormal'], now, th['lab_max_age_days']),
        'MISSING_TEST': evaluate_checklist(inputs['checklist']),
    }


def _hash(snapshot, results):
    payload = json.dumps({'snapshot': snapshot, 'results': results, 'ruleset': RULESET_VERSION},
                         sort_keys=True, cls=DjangoJSONEncoder)
    return hashlib.sha256(payload.encode()).hexdigest()


def _decimal(value):
    return Decimal(str(round(value, 4))) if value is not None else None


def _save(patient, assessment_type, results, snapshot, columns, recommendation, trigger, now,
          case=None, case_donor=None):
    """Create a new current assessment unless nothing changed. Returns (assessment, created)."""
    results_json = json.loads(json.dumps({code: r.to_dict() for code, r in results.items()}, cls=DjangoJSONEncoder))
    snapshot_json = json.loads(json.dumps(snapshot, cls=DjangoJSONEncoder))
    input_hash = _hash(snapshot_json, results_json)
    current = CDSSAssessment.objects.select_for_update().filter(
        patient=patient, assessment_type=assessment_type, case_donor=case_donor, is_current=True).first()
    if current is not None and current.input_hash == input_hash:
        return current, False
    if current is not None:
        current.is_current = False
        current.save(update_fields=['is_current'])
    assessment = CDSSAssessment.objects.create(
        patient=patient, assessment_type=assessment_type, case=case, case_donor=case_donor,
        input_snapshot=snapshot_json, results=results_json, input_hash=input_hash,
        ruleset_version=RULESET_VERSION, recommendation='\n'.join(recommendation), trigger=trigger,
        created_at=now, **columns)
    flags = [flag for result in results.values() for flag in result.flags]
    alerts.notify_new(patient, alerts.reconcile(assessment, flags, now))
    return assessment, True


def run_liver(patient_id, trigger, *, dialysis=None, now=None):
    """
    Liver assessment (MELD, Milan, AFP, abnormal labs, checklist) for one patient. `dialysis` is a new
    clinician entry {'value', 'entered_at', 'entered_by'} from a manual recalculation, or None.
    """
    now = now or timezone.now()
    with transaction.atomic():
        patient = Patient.objects.select_for_update().get(pk=patient_id)
        th = collectors.load_thresholds()
        current = CDSSAssessment.objects.filter(patient=patient, assessment_type=T.LIVER, is_current=True).first()
        inputs, snapshot = collectors.collect_liver(patient, now, th, current, dialysis)
        results = evaluate_liver(inputs, th, now)
        columns = {'meld_score': results['MELD'].values.get('meld'),
                   'meld_na_score': results['MELD'].values.get('meld_na'),
                   'milan_status': results['MILAN'].values['milan_status'],
                   'analysis_id': inputs['analysis_id']}
        recs = recommendations.for_liver(results['MELD'], results['MILAN'], results['AFP'])
        return _save(patient, T.LIVER, results, snapshot, columns, recs, trigger, now)


def run_donor(case_donor_id, trigger, *, now=None):
    """Donor suitability for one CaseDonor. A withdrawn donor's check is retired, not re-run."""
    now = now or timezone.now()
    with transaction.atomic():
        case_donor = CaseDonor.objects.select_related('case__recipient').get(pk=case_donor_id)
        donor = Patient.objects.select_for_update().get(pk=case_donor.donor_id)
        if case_donor.status == CaseDonor.Status.WITHDRAWN:
            retire_donor(case_donor, now)
            return None, False
        th = collectors.load_thresholds()
        inp, checklist, snapshot = collectors.collect_donor(case_donor, now, th)
        donor_result = evaluate_donor(inp, th)
        results = {'DONOR': donor_result, 'MISSING_TEST': evaluate_checklist(checklist)}
        columns = {'grwr_percent': _decimal(donor_result.values['grwr_percent']),
                   'remnant_percent': _decimal(donor_result.values['remnant_percent']),
                   'analysis_id': snapshot['volumetry'].get('analysis_id') if inp.volumetry else None}
        return _save(donor, T.DONOR, results, snapshot, columns, recommendations.for_donor(donor_result),
                     trigger, now, case=case_donor.case, case_donor=case_donor)


def retire_donor(case_donor, now):
    """The donor left the case: their check is no longer current and its alerts are resolved."""
    CDSSAssessment.objects.filter(case_donor=case_donor, is_current=True).update(is_current=False)
    alerts.resolve_scope(T.DONOR, case_donor.donor_id, case_donor.pk, now)


def gets_liver_assessment(patient):
    """Liver patients and recipients. Living donors get donor checks instead (MELD does not apply)."""
    return patient.category != Patient.Category.DONOR


def case_donors_of(patient_id):
    """CaseDonor rows where the patient is the donor or the recipient."""
    return list(CaseDonor.objects.filter(Q(donor_id=patient_id) | Q(case__recipient_id=patient_id))
                .values_list('pk', flat=True))


def run_for_patient(patient_id, trigger, *, dialysis=None, now=None):
    """Every assessment that applies to the patient. Returns the assessments that are now current."""
    patient = Patient.objects.get(pk=patient_id)
    current = []
    if gets_liver_assessment(patient):
        current.append(run_liver(patient_id, trigger, dialysis=dialysis, now=now)[0])
    for case_donor_id in case_donors_of(patient_id):
        assessment, _ = run_donor(case_donor_id, trigger, now=now)
        if assessment is not None:
            current.append(assessment)
    return current

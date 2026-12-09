"""
Read the database into the engine's input dataclasses, and into a JSON snapshot that is stored with the
assessment. Only data the rules use is read. Imaging (Milan, volumetry) is not available until Phase B.
"""
from dataclasses import asdict
from datetime import timedelta

from django.db.models import Q
from django.utils.dateparse import parse_datetime

from apps.labs.models import LabOrder, LabResult, LabTest
from apps.transplant.models import CaseDonor, ChecklistItem, TransplantCase

from ..engine import units
from ..engine.registry import default_thresholds
from ..engine.types import ChecklistEntry, DonorInput, LabValue
from ..models import CDSSThreshold

HISTORY_PER_TEST = 12           # results kept per CDSS test in the snapshot (trends, AFP history)
DIALYSIS_VALID_DAYS = 7         # a clinician-entered dialysis status is reused for this long
WORKUP_STAGES = ('referred', 'under_evaluation')   # same stages as notifications.tasks.CHECKLIST_STAGES
CLOSED_CASE_STATUSES = ('closed', 'rejected')
CDSS_CODES = (units.BILI_T, units.INR, units.CREAT, units.NA, units.ALB, units.AFP, units.ALT, units.AST)
ABNORMAL_FLAGS = ('critical', 'high', 'low')


def load_thresholds():
    """Current threshold values; a rule missing from the table uses its default."""
    values = default_thresholds()
    for row in CDSSThreshold.objects.all():
        if row.rule_name in values:
            values[row.rule_name] = float(row.value)
    return values


def _lab_value(result):
    return LabValue(code=result.lab_test.code, value=float(result.value), unit=result.lab_test.unit,
                    time=result.result_time or result.lab_order.order_date, result_id=result.pk,
                    order_id=result.lab_order_id, flag=result.flag, name=result.lab_test.name)


def lab_history(patient):
    """code -> list[LabValue] newest first: every result with a value, cancelled orders excluded."""
    rows = (LabResult.objects.filter(lab_order__patient=patient, value__isnull=False)
            .exclude(lab_order__status=LabOrder.Status.CANCELLED).select_related('lab_test', 'lab_order'))
    values = sorted((_lab_value(r) for r in rows), key=lambda v: (v.time, v.result_id), reverse=True)
    history = {}
    for value in values:
        history.setdefault(value.code, []).append(value)
    return history


def pending_checklist(patient):
    """Pending required checklist items of `patient` in cases still being worked up; None when no such case."""
    in_workup = TransplantCase.objects.filter(
        Q(recipient=patient) | Q(case_donors__donor=patient), status__in=WORKUP_STAGES).exists()
    if not in_workup:
        return None
    items = ChecklistItem.objects.filter(patient=patient, is_required=True, status=ChecklistItem.Status.PENDING,
                                         case__status__in=WORKUP_STAGES).order_by('case_id', 'item_name')
    return [ChecklistEntry(i.pk, i.case_id, i.item_name, i.item_type) for i in items]


def dialysis_entry(current, override, now):
    """
    The dialysis status to use: a new clinician entry (`override`), or the last one stored on the current
    assessment if it is at most DIALYSIS_VALID_DAYS old. None when not recorded.
    """
    if override is not None:
        return override
    entry = (current.input_snapshot or {}).get('dialysis') if current else None
    if not entry:
        return None
    entered = parse_datetime(entry['entered_at']) if isinstance(entry['entered_at'], str) else entry['entered_at']
    return entry if entered and entered >= now - timedelta(days=DIALYSIS_VALID_DAYS) else None


def _patient_basics(patient, today):
    return {'id': patient.pk, 'mrn': patient.mrn, 'sex': patient.sex, 'date_of_birth': patient.date_of_birth,
            'age': patient.age_on(today) if patient.date_of_birth else None, 'category': patient.category}


def collect_liver(patient, now, thresholds, current=None, dialysis=None):
    """Inputs of a liver_assessment. Returns (inputs for the engine, JSON snapshot)."""
    history = lab_history(patient)
    afp_test = LabTest.objects.filter(code=units.AFP).values_list('normal_max', flat=True).first()
    latest_abnormal = [values[0] for values in history.values() if values[0].flag in ABNORMAL_FLAGS]
    checklist = pending_checklist(patient)
    entry = dialysis_entry(current, dialysis, now)
    basics = _patient_basics(patient, now.date())
    inputs = {
        'age': basics['age'], 'female': patient.sex == 'female', 'history': history,
        'afp_normal_max': float(afp_test) if afp_test is not None else None,
        'latest_abnormal': latest_abnormal, 'checklist': checklist,
        'dialysis': entry['value'] if entry else None, 'milan': None,
    }
    snapshot = {
        'patient': basics,
        # AFP keeps its whole history: the "ever above 1000" rule uses every earlier value.
        'labs': {code: [asdict(v) for v in (history.get(code, []) if code == units.AFP
                                            else history.get(code, [])[:HISTORY_PER_TEST])]
                 for code in CDSS_CODES},
        'afp_normal_max': inputs['afp_normal_max'],
        'latest_abnormal': [asdict(v) for v in latest_abnormal],
        'checklist': [asdict(e) for e in checklist] if checklist is not None else None,
        'dialysis': entry,
        'imaging': {'available': False, 'note': 'Imaging module not available yet (Phase B).'},
        'thresholds': thresholds,
    }
    return inputs, snapshot


def collect_donor(case_donor, now, thresholds):
    """Inputs of a donor_suitability check for one CaseDonor. Returns (DonorInput, checklist, snapshot)."""
    donor, recipient = case_donor.donor, case_donor.case.recipient
    inp = DonorInput(
        donor_age=donor.age_on(now.date()) if donor.date_of_birth else None,
        donor_weight_kg=float(donor.weight_kg) if donor.weight_kg else None,
        donor_height_cm=float(donor.height_cm) if donor.height_cm else None,
        donor_blood_group=donor.blood_group, recipient_blood_group=recipient.blood_group,
        recipient_weight_kg=float(recipient.weight_kg) if recipient.weight_kg else None,
        volumetry=None, imaging_available=False,
    )
    checklist = pending_checklist(donor)
    snapshot = {
        'donor': _patient_basics(donor, now.date()) | {'weight_kg': inp.donor_weight_kg,
                                                       'height_cm': inp.donor_height_cm,
                                                       'blood_group': donor.blood_group},
        'recipient': {'id': recipient.pk, 'mrn': recipient.mrn, 'weight_kg': inp.recipient_weight_kg,
                      'blood_group': recipient.blood_group},
        'case': {'id': case_donor.case_id, 'status': case_donor.case.status},
        'case_donor': {'id': case_donor.pk, 'status': case_donor.status},
        'volumetry': None,
        'checklist': [asdict(e) for e in checklist] if checklist is not None else None,
        'imaging': {'available': False, 'note': 'Imaging module not available yet (Phase B).'},
        'thresholds': thresholds,
    }
    return inp, checklist, snapshot


def open_cases_for(patient):
    """Open transplant cases where `patient` is the recipient or a (non-withdrawn) donor."""
    return list(TransplantCase.objects.filter(
        Q(recipient=patient) | Q(case_donors__donor=patient, case_donors__status__in=[
            s for s in CaseDonor.Status.values if s != CaseDonor.Status.WITHDRAWN]))
        .exclude(status__in=CLOSED_CASE_STATUSES).select_related('referred_by__user', 'coordinator__user')
        .distinct())

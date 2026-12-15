"""
Read the database into the engine's input dataclasses, and into a JSON snapshot that is stored with the
assessment. Only data the rules use is read. Imaging for Milan comes from the newest AI analysis the
radiologist accepted or edited, and the report of the same study (Phase B). Donor GRWR and remnant use the
newest volumetry split a radiologist confirmed for that case donor (ai_analysis.VolumetryResult).
"""
from dataclasses import asdict
from datetime import date, timedelta

from django.db.models import Q
from django.utils.dateparse import parse_datetime

from apps.ai_analysis.models import AIAnalysis, Lesion, RadiologyReport, VolumetryResult
from apps.labs.models import LabOrder, LabResult, LabTest
from apps.transplant.models import CaseDonor, ChecklistItem, TransplantCase

from ..engine import units
from ..engine.registry import default_thresholds
from ..engine.types import ChecklistEntry, DonorInput, LabValue, LesionInput, MilanInput, VolumetryInput
from ..models import CDSSThreshold

HISTORY_PER_TEST = 12           # results kept per CDSS test in the snapshot (trends, AFP history)
DATASET_DATE_DAYS = 5 * 365
DIALYSIS_VALID_DAYS = 7        # a clinician-entered dialysis status is reused for this long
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


def _scan_date(study):
    """Study date from the DICOM header (YYYYMMDD), else the upload date (also when the header date is a dataset date)."""
    uploaded = study.created_at.date()
    try:
        scanned = date(int(study.study_date[:4]), int(study.study_date[4:6]), int(study.study_date[6:8]))
    except (TypeError, ValueError):
        return uploaded
    return uploaded if (uploaded - scanned).days > DATASET_DATE_DAYS else scanned


def collect_imaging(patient, now, thresholds):
    """
    Milan input from confirmed imaging. Returns (MilanInput, snapshot, analysis or None).
    Only an analysis reviewed as accepted or edited is used (spec 4.23); rejected lesions are left out (4.24).
    """
    liver = AIAnalysis.objects.filter(study__patient=patient, analysis_type=AIAnalysis.AnalysisType.LIVER_LESION,
                                      status=AIAnalysis.Status.COMPLETED)
    awaiting = list(liver.filter(review_status=AIAnalysis.ReviewStatus.PENDING).order_by('pk')
                    .values_list('pk', flat=True))
    analysis = (liver.filter(review_status__in=[AIAnalysis.ReviewStatus.ACCEPTED, AIAnalysis.ReviewStatus.EDITED])
                .select_related('study', 'reviewed_by__user').order_by('-reviewed_at', '-pk').first())
    if analysis is None:
        return (MilanInput(False, False, None, None, awaiting_review=awaiting),
                {'available': False, 'awaiting_review': awaiting,
                 'note': 'No AI liver analysis accepted or edited by a radiologist yet.'}, None)

    report = RadiologyReport.objects.filter(study=analysis.study).first()
    signed = report is not None and report.status == RadiologyReport.Status.SIGNED
    lesions = [LesionInput(lesion.pk, lesion.lesion_no,
                           float(lesion.confirmed_diameter_mm) if lesion.confirmed_diameter_mm is not None else None,
                           lesion.counts_as_hcc, lesion.couinaud_segment)
               for lesion in analysis.lesions.exclude(review_status=Lesion.ReviewStatus.REJECTED)]
    scan_date = _scan_date(analysis.study)
    age_days = (now.date() - scan_date).days
    max_age = thresholds['imaging_max_age_days']
    stale = (f'confirmed imaging from the last {max_age:g} days (newest reviewed scan is {age_days} days old)'
             if age_days > max_age else '')
    milan = MilanInput(True, signed, (report.vascular_invasion or None) if signed else None,
                       (report.extrahepatic_spread or None) if signed else None, lesions,
                       stale=stale, awaiting_review=awaiting)
    snapshot = {
        'available': True, 'analysis_id': analysis.pk, 'study_id': analysis.study_id,
        'study_description': analysis.study.study_description, 'scan_date': scan_date, 'age_days': age_days,
        'model_version': analysis.model_version, 'review_status': analysis.review_status,
        'reviewed_by': analysis.reviewed_by.user.get_full_name() if analysis.reviewed_by else '',
        'reviewed_at': analysis.reviewed_at, 'confirmed_liver_volume_ml': analysis.confirmed_liver_volume_ml,
        'lesions': [asdict(lesion) for lesion in lesions],
        'rejected_lesions': analysis.lesions.filter(review_status=Lesion.ReviewStatus.REJECTED).count(),
        'report': None if report is None else {
            'report_id': report.pk, 'status': report.status, 'signed_at': report.signed_at,
            'lirads_category': report.lirads_category, 'impression': report.impression,
            'vascular_invasion': report.vascular_invasion, 'extrahepatic_spread': report.extrahepatic_spread},
        'awaiting_review': awaiting,
    }
    return milan, snapshot, analysis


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
    milan, imaging, analysis = collect_imaging(patient, now, thresholds)
    inputs = {
        'age': basics['age'], 'female': patient.sex == 'female', 'history': history,
        'afp_normal_max': float(afp_test) if afp_test is not None else None,
        'latest_abnormal': latest_abnormal, 'checklist': checklist,
        'dialysis': entry['value'] if entry else None, 'milan': milan,
        'analysis_id': analysis.pk if analysis else None,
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
        'imaging': imaging,
        'thresholds': thresholds,
    }
    return inputs, snapshot


def collect_volumetry(case_donor, now, thresholds):
    """
    The confirmed graft / remnant split of a case donor. Returns (VolumetryInput or None, missing text, snapshot).
    Not used when its AI analysis was re-reviewed afterwards (rejected, or a new liver volume) or is too old.
    """
    volumetry = (VolumetryResult.objects.filter(case_donor=case_donor)
                 .select_related('analysis__study', 'confirmed_by__user').order_by('-confirmed_at', '-pk').first())
    if volumetry is None:
        return None, '', {'available': False, 'note': 'No donor volumetry confirmed by a radiologist yet.'}
    analysis = volumetry.analysis
    scan_date = _scan_date(analysis.study)
    age_days = (now.date() - scan_date).days
    max_age = thresholds['imaging_max_age_days']
    missing = ''
    if (analysis.review_status not in (AIAnalysis.ReviewStatus.ACCEPTED, AIAnalysis.ReviewStatus.EDITED)
            or analysis.confirmed_liver_volume_ml != volumetry.total_volume_ml):
        missing = 'confirmed volumetry (the AI review changed after the split was confirmed: confirm it again)'
    elif age_days > max_age:
        missing = (f'confirmed volumetry from the last {max_age:g} days '
                   f'(newest confirmed scan is {age_days} days old)')
    snapshot = {
        'available': not missing, 'volumetry_id': volumetry.pk, 'analysis_id': analysis.pk,
        'study_id': analysis.study_id, 'scan_date': scan_date, 'age_days': age_days,
        'model_version': analysis.model_version, 'graft_type': volumetry.graft_type,
        'total_volume_ml': volumetry.total_volume_ml, 'graft_volume_ml': volumetry.graft_volume_ml,
        'remnant_volume_ml': volumetry.remnant_volume_ml, 'remnant_percent': volumetry.remnant_percent,
        'confirmed_by': volumetry.confirmed_by.user.get_full_name() if volumetry.confirmed_by else '',
        'confirmed_at': volumetry.confirmed_at, 'not_used': missing,
    }
    if missing:
        return None, missing, snapshot
    return (VolumetryInput(float(volumetry.total_volume_ml), float(volumetry.graft_volume_ml),
                           float(volumetry.remnant_volume_ml), volumetry.graft_type), '', snapshot)


def collect_donor(case_donor, now, thresholds):
    """Inputs of a donor_suitability check for one CaseDonor. Returns (DonorInput, checklist, snapshot)."""
    donor, recipient = case_donor.donor, case_donor.case.recipient
    volumetry, volumetry_missing, volumetry_snapshot = collect_volumetry(case_donor, now, thresholds)
    inp = DonorInput(
        donor_age=donor.age_on(now.date()) if donor.date_of_birth else None,
        donor_weight_kg=float(donor.weight_kg) if donor.weight_kg else None,
        donor_height_cm=float(donor.height_cm) if donor.height_cm else None,
        donor_blood_group=donor.blood_group, recipient_blood_group=recipient.blood_group,
        recipient_weight_kg=float(recipient.weight_kg) if recipient.weight_kg else None,
        volumetry=volumetry, imaging_available=True, volumetry_missing=volumetry_missing,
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
        'volumetry': volumetry_snapshot,
        'checklist': [asdict(e) for e in checklist] if checklist is not None else None,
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

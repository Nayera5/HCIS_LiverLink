"""
The only CDSS functions other apps call. Each one schedules a run for after the caller's transaction
commits; the run is synchronous (no Celery). A failed run is logged and never breaks the caller's
request or rolls back its data.
"""
import logging

from django.db import transaction

logger = logging.getLogger(__name__)

# Patient fields the rules read (MELD/donor age, sex for MELD 3.0, BMI, GRWR, ABO, liver vs donor).
PATIENT_FIELDS = frozenset({'date_of_birth', 'sex', 'weight_kg', 'height_cm', 'blood_group', 'category'})


def _schedule(description, func, *args):
    def run():
        try:
            func(*args)
        except Exception:  # never let decision support break the clinical workflow
            logger.exception('CDSS run failed (%s)', description)
    transaction.on_commit(run)


def _run_patient(patient_id, trigger):
    from .runner import run_for_patient
    run_for_patient(patient_id, trigger)


def _run_liver(patient_id, trigger):
    from apps.registry.models import Patient

    from .runner import gets_liver_assessment, run_liver
    if gets_liver_assessment(Patient.objects.get(pk=patient_id)):
        run_liver(patient_id, trigger)


def _run_donor(case_donor_id, trigger):
    from .runner import run_donor
    run_donor(case_donor_id, trigger)


def lab_result_saved(result):
    """labs.services.record_result (manual entry and HL7)."""
    _schedule('lab result', _run_liver, result.lab_order.patient_id, 'lab_result')


def patient_changed(patient, changed_fields):
    """Registry edits. Runs only when a field the rules use changed."""
    if PATIENT_FIELDS & set(changed_fields):
        _schedule('patient update', _run_patient, patient.pk, 'patient_update')


def case_donor_changed(case_donor):
    """Donor added to a case or its status changed."""
    _schedule('case donor', _run_donor, case_donor.pk, 'case_donor')


def case_workup_changed(case):
    """Checklist item or case status changed: the missing-test checks of recipient and donors change."""
    _schedule('case work-up', _run_patient, case.recipient_id, 'case_workup')
    for donor_id in case.case_donors.values_list('donor_id', flat=True):
        _schedule('case work-up', _run_patient, donor_id, 'case_workup')


def checklist_item_changed(item):
    _schedule('checklist', _run_patient, item.patient_id, 'checklist')


def current_assessment_ids(case):
    """IDs of the current assessments of a case (recipient's liver assessment and each donor's check)."""
    from django.db.models import Q

    from ..models import CDSSAssessment
    return list(CDSSAssessment.objects.filter(
        Q(patient_id=case.recipient_id, assessment_type=CDSSAssessment.AssessmentType.LIVER)
        | Q(case_donor__case=case), is_current=True).order_by('pk').values_list('pk', flat=True))


def imaging_changed(patient_id):
    """
    An AI analysis finished or was reviewed, a radiology report was signed (Milan inputs), or a donor's
    volumetry was confirmed (GRWR and remnant). Re-runs the liver assessment and the patient's donor checks.
    """
    _schedule('imaging', _run_patient, patient_id, 'imaging')


def thresholds_changed():
    from .daily import rerun_all
    _schedule('threshold change', rerun_all, 'threshold_change')

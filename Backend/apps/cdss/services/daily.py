"""
Daily check without Celery: re-run every assessment that matters so stale or missing inputs show up.
Runs from `python manage.py cdss_check` (add --loop to repeat), and at most once a day when the alert
inbox is opened (run_daily_check_if_due). Also used to re-run everything after a threshold change.
"""
import logging
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from apps.transplant.models import CaseDonor

from ..models import CDSSAssessment
from . import collectors, runner

logger = logging.getLogger(__name__)

LAST_RUN_KEY = 'cdss:daily-check:last-run'
INTERVAL = timedelta(days=1)


def targets():
    """(patient ids for liver assessments, case donor ids) to re-run."""
    open_case = ~Q(case__status__in=collectors.CLOSED_CASE_STATUSES)
    liver = set(CDSSAssessment.objects.filter(assessment_type=CDSSAssessment.AssessmentType.LIVER, is_current=True)
                .values_list('patient_id', flat=True))
    liver |= set(CaseDonor.objects.filter(open_case).values_list('case__recipient_id', flat=True))
    donors = set(CaseDonor.objects.filter(open_case).exclude(status=CaseDonor.Status.WITHDRAWN)
                 .values_list('pk', flat=True))
    donors |= set(CDSSAssessment.objects.filter(assessment_type=CDSSAssessment.AssessmentType.DONOR,
                                                is_current=True).values_list('case_donor_id', flat=True))
    return sorted(liver), sorted(donors)


def rerun_all(trigger='daily'):
    """Re-run every target. One failure does not stop the others. Returns (runs, new assessments)."""
    from apps.registry.models import Patient

    runs = created = 0
    liver_ids, donor_ids = targets()
    for patient in Patient.objects.filter(pk__in=liver_ids):
        if not runner.gets_liver_assessment(patient):
            continue
        try:
            created += runner.run_liver(patient.pk, trigger)[1]
            runs += 1
        except Exception:
            logger.exception('CDSS %s run failed for patient %s', trigger, patient.pk)
    for case_donor_id in donor_ids:
        try:
            created += runner.run_donor(case_donor_id, trigger)[1]
            runs += 1
        except Exception:
            logger.exception('CDSS %s run failed for case donor %s', trigger, case_donor_id)
    return runs, created


def run_daily_check_if_due():
    """Run rerun_all('daily') unless it already ran in the last day. Never raises."""
    if not cache.add(LAST_RUN_KEY, timezone.now().isoformat(), timeout=INTERVAL.total_seconds()):
        return None
    try:
        return rerun_all('daily')
    except Exception:
        logger.exception('CDSS daily check failed')
        return None

"""
AI analysis workflow:

    request_analysis   the radiologist asks for a run on one CT series of a DICOM study
    run_analysis       background thread: zip the series' stored files, send them to the AI service,
                       check the job every AI_POLL_SECONDS, then save the result (save_result)
    refresh            check the job once more by hand (e.g. after a server restart stopped the thread)
    review             the radiologist accepts, edits or rejects; AI and confirmed values are both kept
    save_report        the radiologist's report of a study (draft), sign_report makes it final

Only analyses reviewed as accepted or edited may be used by the CDSS (spec 4.23). Every finished run, review
and signed report re-runs the patient's CDSS liver assessment (Milan check).
"""
import logging
import tempfile
import threading
import time
import zipfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pydicom
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.cdss.services import hooks as cdss_hooks
from apps.radiology.models import DicomInstance

from . import client
from .models import AIAnalysis, Lesion, RadiologyReport

logger = logging.getLogger(__name__)

S = AIAnalysis.Status
R = AIAnalysis.ReviewStatus


class AnalysisError(Exception):
    """A request that cannot be done (shown to the user as a 400)."""


# --------------------------------------------------------------------------- start a run

def ct_series(study):
    """CT series of a study that can be analysed: [{'series_instance_uid', 'series_description', 'images'}]."""
    series = {}
    for item in study.instances.filter(series_instance_uid__gt=''):
        row = series.setdefault(item.series_instance_uid, {
            'series_instance_uid': item.series_instance_uid,
            'series_description': item.series_description, 'images': 0})
        row['images'] += 1
    return list(series.values())


def request_analysis(study, staff, series_instance_uid, acquisition_number=''):
    images = study.instances.filter(series_instance_uid=series_instance_uid).count()
    if not images:
        raise AnalysisError('This series is not in the study.')
    minimum = getattr(settings, 'AI_MIN_CT_SLICES', 20)
    if images < minimum:
        raise AnalysisError(f'This series has {images} image(s); the AI needs a CT volume of at least '
                            f'{minimum} slices. Upload the whole series.')
    if AIAnalysis.objects.filter(study=study, series_instance_uid=series_instance_uid,
                                 acquisition_number=acquisition_number,
                                 status__in=[S.QUEUED, S.RUNNING]).exists():
        raise AnalysisError('An AI analysis of this series is already running.')

    analysis = AIAnalysis.objects.create(study=study, series_instance_uid=series_instance_uid,
                                         acquisition_number=acquisition_number, requested_by=staff)
    if settings.AI_ANALYSIS_ASYNC:
        transaction.on_commit(lambda: threading.Thread(
            target=_run_in_background, args=(analysis.pk,), daemon=True, name=f'ai-analysis-{analysis.pk}').start())
    else:
        transaction.on_commit(lambda: run_analysis(analysis.pk))
    return analysis


def _run_in_background(analysis_id):
    try:
        run_analysis(analysis_id)
    except Exception:
        logger.exception('AI analysis %s failed', analysis_id)
    finally:
        close_old_connections()  # this thread opened its own database connection


def _zip_series(analysis, zip_path):
    files = DicomInstance.objects.filter(study=analysis.study, series_instance_uid=analysis.series_instance_uid)
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            with item.file.open('rb') as f:
                zf.writestr(f'{item.instance_id}.dcm', f.read())


def run_analysis(analysis_id):
    """Send the series, wait for the AI service, save the result. Errors end as status 'failed'."""
    analysis = AIAnalysis.objects.get(pk=analysis_id)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / 'series.zip'
            _zip_series(analysis, zip_path)
            job = client.submit(zip_path, analysis.series_instance_uid, analysis.acquisition_number)
        _set(analysis, status=S.RUNNING, ai_job_id=job['job_id'], started_at=timezone.now())

        deadline = time.monotonic() + settings.AI_JOB_TIMEOUT_MINUTES * 60
        while True:
            job = client.get_job(analysis.ai_job_id)
            if job['status'] in ('completed', 'failed'):
                break
            if time.monotonic() > deadline:
                raise client.AIServiceError(f'No result after {settings.AI_JOB_TIMEOUT_MINUTES} minutes.')
            time.sleep(settings.AI_POLL_SECONDS)
        _apply_job(analysis, job)
    except client.AIServiceError as exc:
        _set(analysis, status=S.FAILED, error_message=str(exc), finished_at=timezone.now())


def refresh(analysis):
    """Check a queued/running job once (the background thread may have stopped with the server)."""
    if analysis.status not in (S.QUEUED, S.RUNNING):
        raise AnalysisError('Only a queued or running analysis can be refreshed.')
    if not analysis.ai_job_id:
        raise AnalysisError('The series was never sent to the AI service; run the analysis again.')
    _apply_job(analysis, client.get_job(analysis.ai_job_id))
    analysis.refresh_from_db()
    return analysis


def _apply_job(analysis, job):
    if job['status'] == 'completed':
        save_result(analysis, job['result'], client.download(analysis.ai_job_id, 'segmentation.dcm')
                    if job['result'].get('input', {}).get('type') == 'dicom' else None)
    elif job['status'] == 'failed':
        _set(analysis, status=S.FAILED, error_message=job.get('error') or 'The AI job failed.',
             finished_at=timezone.now())


def _set(analysis, **fields):
    for name, value in fields.items():
        setattr(analysis, name, value)
    analysis.save(update_fields=list(fields))


@transaction.atomic
def save_result(analysis, result, seg_bytes):
    """Store the AI's numbers and the DICOM SEG file; lesions wait for the radiologist's review."""
    analysis.lesions.all().delete()
    for item in result['lesions']:
        Lesion.objects.create(
            analysis=analysis, lesion_no=item['lesion_no'], couinaud_segment=item.get('couinaud_segment') or '',
            ai_diameter_mm=Decimal(str(item['longest_axial_diameter_mm'])),
            ai_volume_ml=Decimal(str(item['volume_ml'])))
    if seg_bytes:
        analysis.seg_series_uid = str(pydicom.dcmread(BytesIO(seg_bytes), stop_before_pixels=True).SeriesInstanceUID)
        analysis.seg_file.save('seg.dcm', ContentFile(seg_bytes), save=False)
    analysis.ai_result = result
    analysis.model_version = result.get('model_version', '')
    analysis.ai_liver_volume_ml = Decimal(str(result['liver_volume_ml']))
    analysis.status = S.COMPLETED
    analysis.error_message = ''
    analysis.finished_at = timezone.now()
    analysis.save()
    cdss_hooks.imaging_changed(analysis.study.patient_id)   # "waiting for review" alert


# --------------------------------------------------------------------------- review

@transaction.atomic
def review(analysis, staff, decision, confirmed_liver_volume_ml=None, lesions=(), note='', classifications=()):
    """
    decision 'accepted': every lesion and the liver volume are confirmed as the AI measured them.
    decision 'edited':   `lesions` lists only the changed ones: {lesion_id, review_status: edited|rejected,
                         confirmed_diameter_mm, confirmed_volume_ml}; the others are accepted as measured.
                         confirmed_liver_volume_ml may replace the AI liver volume.
    decision 'rejected': the whole result is wrong; nothing is confirmed and the CDSS will not use it.
    `classifications`: {lesion_id, lirads_category} of lesions that are kept (accepted or edited decision).
    Once the study's report is signed, the review is final.
    """
    if analysis.status != S.COMPLETED:
        raise AnalysisError('Only a completed analysis can be reviewed.')
    if RadiologyReport.objects.filter(study=analysis.study, status=RadiologyReport.Status.SIGNED).exists():
        raise AnalysisError('The report of this study is signed: the AI review can no longer change.')
    if decision == R.REJECTED and classifications:
        raise AnalysisError('A rejected result has no lesions to classify.')
    if decision not in (R.ACCEPTED, R.EDITED, R.REJECTED):
        raise AnalysisError('Decision must be accepted, edited or rejected.')
    if decision != R.EDITED and (lesions or confirmed_liver_volume_ml is not None):
        raise AnalysisError('Changed values can only be sent with the decision "edited".')

    changes = {item['lesion_id']: item for item in lesions}
    categories = {item['lesion_id']: item['lirads_category'] for item in classifications}
    own = {lesion.pk: lesion for lesion in analysis.lesions.all()}
    if (set(changes) | set(categories)) - set(own):
        raise AnalysisError('A lesion does not belong to this analysis.')

    for lesion in own.values():
        change = changes.get(lesion.pk)
        if decision == R.REJECTED or (change and change['review_status'] == Lesion.ReviewStatus.REJECTED):
            lesion.review_status = Lesion.ReviewStatus.REJECTED
            lesion.confirmed_diameter_mm = lesion.confirmed_volume_ml = None
        elif change:
            lesion.review_status = Lesion.ReviewStatus.EDITED
            lesion.confirmed_diameter_mm = change['confirmed_diameter_mm']
            lesion.confirmed_volume_ml = change.get('confirmed_volume_ml', lesion.ai_volume_ml)
        else:
            lesion.review_status = Lesion.ReviewStatus.ACCEPTED
            lesion.confirmed_diameter_mm, lesion.confirmed_volume_ml = lesion.ai_diameter_mm, lesion.ai_volume_ml
        if lesion.review_status == Lesion.ReviewStatus.REJECTED:
            if categories.get(lesion.pk):
                raise AnalysisError(f'Lesion {lesion.lesion_no} is rejected: it cannot have a LI-RADS category.')
            lesion.lirads_category = ''
        elif lesion.pk in categories:
            lesion.lirads_category = categories[lesion.pk]
        lesion.save()

    if decision == R.REJECTED:
        analysis.confirmed_liver_volume_ml = None
    elif confirmed_liver_volume_ml is not None:
        analysis.confirmed_liver_volume_ml = confirmed_liver_volume_ml
    else:
        analysis.confirmed_liver_volume_ml = analysis.ai_liver_volume_ml
    analysis.review_status = decision
    analysis.reviewed_by = staff
    analysis.reviewed_at = timezone.now()
    analysis.review_note = note
    analysis.save()
    cdss_hooks.imaging_changed(analysis.study.patient_id)
    return analysis


# --------------------------------------------------------------------------- radiology report

REPORT_FIELDS = ('findings', 'impression', 'lirads_category', 'vascular_invasion', 'extrahepatic_spread')


@transaction.atomic
def save_report(study, staff, data):
    """Create or change the draft report of a study. Returns (report, changes)."""
    report = RadiologyReport.objects.select_for_update().filter(study=study).first()
    if report is not None and report.status == RadiologyReport.Status.SIGNED:
        raise AnalysisError('A signed report cannot be changed.')
    if report is None:
        report = RadiologyReport(study=study, radiologist=staff)
    changes = {}
    for name in REPORT_FIELDS:
        if name in data and getattr(report, name) != data[name]:
            changes[name] = [getattr(report, name), data[name]]
            setattr(report, name, data[name])
    report.radiologist = staff   # the last radiologist who wrote it signs it
    report.save()
    return report, changes


@transaction.atomic
def sign_report(study, staff):
    """Make the report final. The Milan check needs invasion and spread stated, and a reviewed AI result."""
    report = RadiologyReport.objects.select_for_update().filter(study=study).first()
    if report is None:
        raise AnalysisError('Write the report before signing it.')
    if report.status == RadiologyReport.Status.SIGNED:
        raise AnalysisError('This report is already signed.')
    missing = [label for name, label in (('impression', 'impression'),
                                         ('vascular_invasion', 'macrovascular invasion'),
                                         ('extrahepatic_spread', 'extrahepatic spread'))
               if not getattr(report, name)]
    if missing:
        raise AnalysisError('Complete before signing: ' + ', '.join(missing) + '.')
    if study.ai_analyses.filter(status=S.COMPLETED, review_status=R.PENDING).exists():
        raise AnalysisError('Review the AI analysis of this study (accept, edit or reject) before signing.')
    report.status = RadiologyReport.Status.SIGNED
    report.signed_at = timezone.now()
    report.radiologist = staff
    report.save()
    cdss_hooks.imaging_changed(study.patient_id)
    return report

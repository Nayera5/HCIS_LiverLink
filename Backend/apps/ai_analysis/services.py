"""
AI analysis workflow:

    request_analysis   the radiologist asks for a run on one CT series of a DICOM study
    run_analysis       background thread: zip the series' stored files, send them to the AI service,
                       check the job every AI_POLL_SECONDS, then save the result (save_result)
    refresh            check the job once more by hand (e.g. after a server restart stopped the thread)
    review             the radiologist accepts, edits or rejects; AI and confirmed values are both kept
    volumetry_proposal / confirm_volumetry
                       a donor's graft / remnant split from the AI segment volumes, confirmed by the radiologist
    save_report        the radiologist's report of a study (draft), sign_report makes it final

Only analyses reviewed as accepted or edited may be used by the CDSS (spec 4.23). Every finished run, review
and signed report re-runs the patient's CDSS assessments (Milan check; donor GRWR and remnant).
"""
import base64
import logging
import tempfile
import threading
import time
import zipfile
import zlib
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import numpy as np
import pydicom
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.cdss.services import hooks as cdss_hooks
from apps.radiology.models import DicomInstance
from apps.registry.models import Patient
from apps.transplant.models import CaseDonor

from . import client
from .models import GRAFT_SEGMENTS, VOLUME_TOLERANCE, AIAnalysis, Lesion, RadiologyReport, VolumetryResult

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
    same_series = AIAnalysis.objects.filter(study=study, series_instance_uid=series_instance_uid,
                                            acquisition_number=acquisition_number)
    fail_lost_runs(same_series.filter(status=S.QUEUED, ai_job_id=''))
    if same_series.filter(status__in=[S.QUEUED, S.RUNNING]).exists():
        raise AnalysisError('An AI analysis of this series is already running.')

    kind = (AIAnalysis.AnalysisType.DONOR_VOLUMETRY if study.patient.category == Patient.Category.DONOR
            else AIAnalysis.AnalysisType.LIVER_LESION)
    analysis = AIAnalysis.objects.create(study=study, series_instance_uid=series_instance_uid, analysis_type=kind,
                                         acquisition_number=acquisition_number, requested_by=staff)
    if settings.AI_ANALYSIS_ASYNC:
        transaction.on_commit(lambda: threading.Thread(
            target=_run_in_background, args=(analysis.pk,), daemon=True, name=f'ai-analysis-{analysis.pk}').start())
    else:
        transaction.on_commit(lambda: run_analysis(analysis.pk))
    return analysis


SERVER_STARTED_AT = timezone.now()  # this module loads when the server starts, before any request
LOST_RUN_MESSAGE = ('Stopped before the scan reached the AI service (the server was restarted or stopped). '
                    'Run the analysis again.')


def fail_lost_runs(analyses):
    """
    Mark as failed the queued runs that never reached the AI service and were requested before this server
    started: the thread sending them died with the old server. Otherwise they would stay queued and block
    a new run of the series. A run requested since the start is never touched, however slow its upload.
    (Any error inside a live thread already ends the run as failed, see _run_in_background.)
    """
    for analysis in analyses:
        if analysis.status == S.QUEUED and not analysis.ai_job_id and analysis.created_at < SERVER_STARTED_AT:
            _set(analysis, status=S.FAILED, error_message=LOST_RUN_MESSAGE, finished_at=timezone.now())


def _run_in_background(analysis_id):
    try:
        run_analysis(analysis_id)
    except Exception as exc:  # anything unexpected: end as failed with the reason, never stay queued/running
        logger.exception('AI analysis %s failed', analysis_id)
        AIAnalysis.objects.filter(pk=analysis_id, status__in=[S.QUEUED, S.RUNNING]).update(
            status=S.FAILED, error_message=f'Unexpected error: {type(exc).__name__}: {exc}'[:2000],
            finished_at=timezone.now())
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
        fail_lost_runs([analysis])
        if analysis.status == S.QUEUED:
            raise AnalysisError('The scan is still being sent to the AI service. Check again in a few minutes.')
        return analysis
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


def labelmap(analysis):
    """
    The AI segmentation for the viewer overlay, read from the stored DICOM SEG (see seg_labelmap).
    Labels: 1 = liver, n + 1 = lesion n, then the Couinaud segments ("Couinaud I" ... "Couinaud VIII", newer runs).
    """
    if not analysis.seg_file:
        raise AnalysisError('This analysis has no segmentation (not finished, or the input was not DICOM).')
    try:
        with analysis.seg_file.open('rb') as f:
            seg = pydicom.dcmread(f)
    except FileNotFoundError:
        raise AnalysisError('The segmentation file of this analysis is missing from storage: run the analysis again.') from None
    return seg_labelmap(seg, analysis.study, analysis.series_instance_uid)


def uploaded_seg_labelmap(instance):
    """
    A DICOM SEG file stored in a study (e.g. the expert segmentation of a dataset) for the viewer overlay, drawn on
    the CT series it names (ReferencedSeriesSequence). Labels = the file's segment numbers.
    """
    if not instance.file:
        raise AnalysisError('The segmentation file is not available in storage.')
    try:
        with instance.file.open('rb') as f:
            seg = pydicom.dcmread(f)
    except FileNotFoundError:
        raise AnalysisError('The segmentation file is not available in storage.') from None
    if str(seg.get('Modality', '')) != 'SEG':
        raise AnalysisError('This file is not a segmentation (DICOM SEG).')
    try:
        series_uid = str(seg.ReferencedSeriesSequence[0].SeriesInstanceUID)
    except (AttributeError, IndexError):
        raise AnalysisError('The segmentation does not name the CT series it was made from.') from None
    return seg_labelmap(seg, instance.study, series_uid)


def segment_kind(label):
    """What a SEG segment shows, from its label: 'liver', 'couinaud', 'lesion' or 'other' (e.g. a dataset's SEG)."""
    text = label.strip().lower()
    if text == 'liver':
        return 'liver'
    if text.startswith('couinaud'):
        return 'couinaud'
    if text.startswith(('lesion', 'tumor', 'tumour')):
        return 'lesion'
    return 'other'


# Drawing order where segments overlap: the liver below, its Couinaud segments over it, lesions on top.
KIND_LAYER = {'liver': 0, 'couinaud': 1, 'other': 1, 'lesion': 2}


def seg_labelmap(seg, study, series_instance_uid):
    """
    A DICOM SEG as label images for the viewer overlay: one label image per CT slice that holds any label, keyed by
    our DicomInstance id (the SEG frames name their CT slice by SOPInstanceUID). Where segments overlap, the upper
    layer is shown (liver < Couinaud segment < lesion; within a layer the higher segment number).
    {rows, columns, segments: [{value, label, kind}], slices: [{instance_id, data}]}, data = base64 of the
    zlib-compressed uint8 label image (rows × columns, row by row).
    """
    frames = seg.pixel_array
    if frames.ndim == 2:
        frames = frames[None]
    rows, columns = int(seg.Rows), int(seg.Columns)
    instance_of = dict(DicomInstance.objects.filter(study=study, series_instance_uid=series_instance_uid)
                       .exclude(sop_instance_uid='').values_list('sop_instance_uid', 'pk'))

    # With a single segment (e.g. liver only, no lesion) the segment number may sit in the shared functional groups.
    shared = seg.get('SharedFunctionalGroupsSequence')
    shared = shared[0] if shared else None

    placed = []  # (segment number, instance id, frame)
    for frame, group in zip(frames, seg.PerFrameFunctionalGroupsSequence):
        try:
            identification = group.get('SegmentIdentificationSequence') or shared.SegmentIdentificationSequence
            number = int(identification[0].ReferencedSegmentNumber)
            source = group.DerivationImageSequence[0].SourceImageSequence[0].ReferencedSOPInstanceUID
        except (AttributeError, IndexError):
            continue
        if source in instance_of:
            placed.append((number, instance_of[source], frame))
    if not placed:
        raise AnalysisError('The segmentation does not refer to any stored image of this series.')

    segments = [{'value': int(s.SegmentNumber), 'label': str(s.SegmentLabel), 'kind': segment_kind(str(s.SegmentLabel))}
                for s in seg.SegmentSequence]
    layer_of = {s['value']: KIND_LAYER[s['kind']] for s in segments}
    images = {}
    for number, instance_id, frame in sorted(placed, key=lambda item: (layer_of.get(item[0], 1), item[0])):
        image = images.setdefault(instance_id, np.zeros((rows, columns), np.uint8))
        image[frame > 0] = number
    return {
        'rows': rows, 'columns': columns,
        'segments': segments,
        'slices': [{'instance_id': pk, 'data': base64.b64encode(zlib.compress(image.tobytes(), 6)).decode('ascii')}
                   for pk, image in images.items()],
    }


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


# --------------------------------------------------------------------------- segment masks of an older run

MASKS_KEY = 'segment_masks_update'   # in ai_result: state of the request, for the viewer


def masks_state(analysis):
    """{'status': queued|running|completed|failed, 'error', 'requested_at', 'finished_at'} or None."""
    return (analysis.ai_result or {}).get(MASKS_KEY)


def _set_masks_state(analysis_id, **state):
    analysis = AIAnalysis.objects.get(pk=analysis_id)
    result = dict(analysis.ai_result or {})
    result[MASKS_KEY] = {**(result.get(MASKS_KEY) or {}), **state}
    analysis.ai_result = result
    analysis.save(update_fields=['ai_result'])
    return analysis


def request_segment_masks(analysis):
    """
    Add the Couinaud segment masks to the DICOM SEG of a finished run that was made before they were saved: only
    the AI's segments model runs (minutes, not the whole analysis). The liver, the lesions, their measurements and
    the review do not change; the new SEG file replaces the old one when it is ready (add_segment_masks).
    """
    if analysis.status != S.COMPLETED or not analysis.ai_job_id or not analysis.seg_file:
        raise AnalysisError('Only a finished AI analysis of DICOM images can get segment masks.')
    if (masks_state(analysis) or {}).get('status') in ('queued', 'running'):
        # Still busy on the AI service? (The thread here may have stopped with a server restart.)
        if (client.get_job(analysis.ai_job_id).get('masks') or {}).get('status') in ('queued', 'running'):
            raise AnalysisError('The segment masks of this analysis are already being made.')
    _set_masks_state(analysis.pk, status='queued', error='', requested_at=timezone.now().isoformat(),
                     finished_at=None)
    if settings.AI_ANALYSIS_ASYNC:
        transaction.on_commit(lambda: threading.Thread(
            target=_masks_in_background, args=(analysis.pk,), daemon=True, name=f'ai-masks-{analysis.pk}').start())
    else:
        transaction.on_commit(lambda: add_segment_masks(analysis.pk))


def _masks_in_background(analysis_id):
    try:
        add_segment_masks(analysis_id)
    except Exception as exc:
        logger.exception('Segment masks of AI analysis %s failed', analysis_id)
        _set_masks_state(analysis_id, status='failed', error=f'Unexpected error: {type(exc).__name__}: {exc}'[:2000],
                         finished_at=timezone.now().isoformat())
    finally:
        close_old_connections()


def add_segment_masks(analysis_id):
    """Send the series again, wait for the AI service, then store its new DICOM SEG (with the segments)."""
    analysis = AIAnalysis.objects.get(pk=analysis_id)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / 'series.zip'
            _zip_series(analysis, zip_path)
            client.add_segment_masks(analysis.ai_job_id, zip_path)
        _set_masks_state(analysis_id, status='running')
        deadline = time.monotonic() + settings.AI_JOB_TIMEOUT_MINUTES * 60
        while True:
            masks = client.get_job(analysis.ai_job_id).get('masks') or {}
            if masks.get('status') in ('completed', 'failed'):
                break
            if time.monotonic() > deadline:
                raise client.AIServiceError(f'No result after {settings.AI_JOB_TIMEOUT_MINUTES} minutes.')
            time.sleep(settings.AI_POLL_SECONDS)
        if masks['status'] == 'failed':
            raise client.AIServiceError(masks.get('error') or 'The AI service could not make the segment masks.')
        seg_bytes = client.download(analysis.ai_job_id, 'segmentation.dcm')
    except client.AIServiceError as exc:
        _set_masks_state(analysis_id, status='failed', error=str(exc)[:2000], finished_at=timezone.now().isoformat())
        return
    analysis = _set_masks_state(analysis_id, status='completed', error='', finished_at=timezone.now().isoformat())
    # The old file is kept in storage; the analysis now points to the new one.
    analysis.seg_series_uid = str(pydicom.dcmread(BytesIO(seg_bytes), stop_before_pixels=True).SeriesInstanceUID)
    analysis.seg_file.save('seg.dcm', ContentFile(seg_bytes), save=False)
    analysis.save(update_fields=['seg_file', 'seg_series_uid'])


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


# --------------------------------------------------------------------------- donor volumetry

CLOSED_CASE_STATUSES = ('closed', 'rejected')


def open_case_donors(patient):
    """The patient's donor links in transplant cases that are still open (not withdrawn)."""
    return list(CaseDonor.objects.filter(donor=patient).exclude(status=CaseDonor.Status.WITHDRAWN)
                .exclude(case__status__in=CLOSED_CASE_STATUSES).select_related('case__recipient')
                .order_by('-added_at'))


def volumetry_outdated(volumetry):
    """True when the analysis was re-reviewed after the split was confirmed (rejected or a new total)."""
    analysis = volumetry.analysis
    return (analysis.review_status not in (R.ACCEPTED, R.EDITED)
            or analysis.confirmed_liver_volume_ml != volumetry.total_volume_ml)


def volumetry_proposal(analysis):
    """
    Proposed graft / remnant volumes of each graft type. The confirmed liver volume is split in proportion to
    the AI's Couinaud segment volumes, so graft + remnant = total. No proposals when the AI result has no
    segment volumes (older runs, or the segments step failed): the radiologist then enters the volumes.
    """
    raw = (analysis.ai_result or {}).get('segment_volumes_ml') or {}
    segments = {name: Decimal(str(ml)) for name, ml in raw.items()}
    total = analysis.confirmed_liver_volume_ml
    segment_sum = sum(segments.values(), Decimal(0))
    proposals = {}
    if total and segment_sum > 0:
        for graft_type, names in GRAFT_SEGMENTS.items():
            graft = (total * sum((segments.get(n, Decimal(0)) for n in names), Decimal(0)) / segment_sum)
            graft = graft.quantize(Decimal('0.1'))
            if 0 < graft < total:
                proposals[graft_type] = {'graft_volume_ml': graft, 'remnant_volume_ml': total - graft,
                                         'remnant_percent': ((total - graft) / total * 100).quantize(Decimal('0.1'))}
    return {'segment_volumes_ml': segments, 'total_volume_ml': total, 'proposals': proposals}


@transaction.atomic
def confirm_volumetry(analysis, staff, graft_type, graft_volume_ml, remnant_volume_ml, case_donor_id=None):
    """Confirm a donor's graft / remnant split; replaces an earlier confirmation of the same analysis."""
    if analysis.review_status not in (R.ACCEPTED, R.EDITED) or not analysis.confirmed_liver_volume_ml:
        raise AnalysisError('Review the AI analysis (accept or edit) before confirming the volumetry.')
    if graft_type not in GRAFT_SEGMENTS:
        raise AnalysisError('Choose a valid graft type.')
    links = open_case_donors(analysis.study.patient)
    if not links:
        raise AnalysisError('This patient is not a donor in an open transplant case.')
    if case_donor_id is not None:
        links = [link for link in links if link.pk == case_donor_id]
        if not links:
            raise AnalysisError("Choose one of this donor's open transplant cases.")
    elif len(links) > 1:
        raise AnalysisError('This donor is in more than one open case: choose the case.')
    total = analysis.confirmed_liver_volume_ml
    if graft_volume_ml <= 0 or remnant_volume_ml <= 0:
        raise AnalysisError('Graft and remnant volumes must be above 0.')
    if abs(graft_volume_ml + remnant_volume_ml - total) > total * Decimal(str(VOLUME_TOLERANCE)):
        raise AnalysisError(f'Graft + remnant ({graft_volume_ml + remnant_volume_ml} mL) must match the confirmed '
                            f'liver volume ({total} mL) within 2%.')
    volumetry, _ = VolumetryResult.objects.update_or_create(analysis=analysis, defaults={
        'case_donor': links[0], 'graft_type': graft_type, 'total_volume_ml': total,
        'graft_volume_ml': graft_volume_ml, 'remnant_volume_ml': remnant_volume_ml,
        'confirmed_by': staff, 'confirmed_at': timezone.now()})
    cdss_hooks.imaging_changed(analysis.study.patient_id)   # donor GRWR and remnant checks
    return volumetry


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

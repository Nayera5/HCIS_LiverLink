"""AI analysis API tests. The AI service is replaced by a fake (client functions are mocked)."""
import base64
import io
import shutil
import tempfile
import zipfile
import zlib
from datetime import timedelta
from pathlib import Path

import numpy as np
import pydicom
from decimal import Decimal
from unittest import mock

from django.core.files.base import ContentFile
from django.test import override_settings
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from apps.accounts.models import AuditLog
from apps.cdss.models import CDSSAssessment, ClinicalAlert
from apps.radiology.models import DicomInstance, DicomStudy, ImagingOrder
from apps.radiology.tests import RadiologyTestBase
from apps.registry.models import Patient
from apps.transplant.models import CaseDonor, TransplantCase

from . import client, services
from .models import AIAnalysis, Lesion, RadiologyReport, VolumetryResult

SERIES, OTHER_SERIES = '1.2.3.100', '1.2.3.200'

RESULT = {
    'model_version': 'TotalSegmentator 2.18.0', 'input': {'type': 'dicom'}, 'liver_volume_ml': 1650.4,
    'lesion_count': 2, 'warnings': ['Couinaud segments skipped: test'],
    'lesions': [
        {'lesion_no': 1, 'volume_ml': 12.5, 'longest_axial_diameter_mm': 31.2, 'couinaud_segment': 'VII'},
        {'lesion_no': 2, 'volume_ml': 1.1, 'longest_axial_diameter_mm': 12.0, 'couinaud_segment': None},
    ],
}


def tiny_dicom(series_uid):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = '1.2.840.10008.5.1.4.1.1.66.4'
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset('x.dcm', {}, file_meta=meta, preamble=b'\0' * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.SeriesInstanceUID = series_uid
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


SEG_BYTES = tiny_dicom('1.2.3.999')


@override_settings(AI_ANALYSIS_ASYNC=False, AI_POLL_SECONDS=0, AI_JOB_TIMEOUT_MINUTES=0,  # a job still running fails at once
                   AI_MIN_CT_SLICES=1)  # the test series hold one or two tiny images
class AIAnalysisBase(RadiologyTestBase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        media = override_settings(MEDIA_ROOT=self.media)
        media.enable()
        self.addCleanup(media.disable)
        ImagingOrder.objects.create(patient=self.other, ordered_by=self.hep.staff_profile,
                                    billing_service=self.service, clinical_indication='Liver CT',
                                    status=ImagingOrder.Status.ACQUIRED, acquired_by=self.rad.staff_profile)
        self.study = DicomStudy.objects.create(patient=self.other, uploaded_by=self.rad, modality='CT')
        for series, count in ((SERIES, 2), (OTHER_SERIES, 1)):
            for _ in range(count):
                item = DicomInstance(study=self.study, series_instance_uid=series, series_description='CT')
                item.file.save('img.dcm', ContentFile(tiny_dicom(series)))
        self.url = f'/api/ai/studies/{self.study.pk}/analyses/'

    def fake_service(self, job_status='completed', result=RESULT, error=''):
        """Patch the AI service client; returns the submit mock."""
        submit = mock.patch.object(client, 'submit', return_value={'job_id': 'job1', 'status': 'queued'}).start()
        mock.patch.object(client, 'get_job', return_value={
            'job_id': 'job1', 'status': job_status, 'result': result, 'error': error}).start()
        mock.patch.object(client, 'download', return_value=SEG_BYTES).start()
        self.addCleanup(mock.patch.stopall)
        return submit

    def run_ai(self, user=None, series=SERIES):
        """POST a run; the run itself happens after the commit, so for a 201 the stored analysis is returned."""
        self.as_(user or self.rad)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(self.url, {'series_instance_uid': series}, format='json')
        if r.status_code == 201:
            r.data = self.client.get(f"/api/ai/analyses/{r.data['analysis_id']}/").data
        return r

    def completed_analysis(self):
        self.fake_service()
        return AIAnalysis.objects.get(pk=self.run_ai().data['analysis_id'])

    def running_analysis(self):
        return AIAnalysis.objects.create(study=self.study, series_instance_uid=SERIES, status='running',
                                         ai_job_id='job1', requested_by=self.rad.staff_profile)

    def review(self, analysis, **data):
        self.as_(self.rad)
        return self.client.post(f'/api/ai/analyses/{analysis.pk}/review/', data, format='json')


class AIAnalysisTests(AIAnalysisBase):
    # ------------------------------------------------------------------ running

    def test_run_sends_only_the_chosen_series_and_saves_the_result(self):
        sent = {}

        def keep_zip(zip_path, series_uid, acquisition_number):
            with zipfile.ZipFile(zip_path) as zf:
                sent['files'] = len(zf.namelist())
            return {'job_id': 'job1', 'status': 'queued'}

        self.fake_service().side_effect = keep_zip
        r = self.run_ai()
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(sent['files'], 2)  # not the image of the other series

        analysis = AIAnalysis.objects.get(pk=r.data['analysis_id'])
        self.assertEqual((analysis.status, analysis.review_status), ('completed', 'pending'))
        self.assertEqual(analysis.ai_liver_volume_ml, Decimal('1650.4'))
        self.assertEqual(analysis.model_version, 'TotalSegmentator 2.18.0')
        self.assertEqual(analysis.seg_series_uid, '1.2.3.999')
        self.assertTrue(analysis.seg_file)
        lesions = list(analysis.lesions.all())
        self.assertEqual([(l.lesion_no, l.couinaud_segment, l.ai_diameter_mm, l.review_status) for l in lesions],
                         [(1, 'VII', Decimal('31.2'), 'pending'), (2, '', Decimal('12.0'), 'pending')])
        self.assertTrue(AuditLog.objects.filter(entity_type='ai_analysis.aianalysis', entity_id=str(analysis.pk),
                                                action='create').exists())
        self.assertEqual(r.data['warnings'], ['Couinaud segments skipped: test'])

        seg = self.client.get(f'/api/ai/analyses/{analysis.pk}/segmentation/')
        self.assertEqual(seg.status_code, 200)
        self.assertEqual(b''.join(seg.streaming_content), SEG_BYTES)

    def test_failed_job_and_unreachable_service_end_as_failed(self):
        self.fake_service(job_status='failed', result=None, error='TotalSegmentator task "total" failed')
        r = self.run_ai()
        self.assertEqual((r.data['status'], r.data['error_message']),
                         ('failed', 'TotalSegmentator task "total" failed'))

        mock.patch.object(client, 'submit', side_effect=client.AIServiceError('not reachable')).start()
        r = self.run_ai()
        self.assertEqual((r.data['status'], r.data['error_message']), ('failed', 'not reachable'))

    def test_wrong_series_and_double_run_are_refused(self):
        self.fake_service()
        self.assertEqual(self.run_ai(series='9.9.9').status_code, 400)
        self.running_analysis()
        self.assertEqual(self.run_ai().status_code, 400)  # this series is already being analysed
        self.assertEqual(self.run_ai(series=OTHER_SERIES).status_code, 201)

    def test_series_too_short_for_a_volume_is_refused(self):
        submit = self.fake_service()
        with override_settings(AI_MIN_CT_SLICES=2):
            r = self.run_ai(series=OTHER_SERIES)  # one image
            self.assertEqual(r.status_code, 400)
            self.assertIn('at least 2 slices', str(r.data))
            self.assertEqual(self.run_ai().status_code, 201)  # two images
        self.assertEqual(submit.call_count, 1)

    def test_removing_the_last_image_keeps_a_study_that_has_an_analysis(self):
        self.fake_service(job_status='failed', result=None, error='boom')
        self.run_ai(series=OTHER_SERIES)
        item = self.study.instances.get(series_instance_uid=OTHER_SERIES)
        others = list(self.study.instances.exclude(pk=item.pk))
        for other in others:  # leave only the one image
            other.delete()
        path = item.file.path
        self.as_(self.rad)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.delete(f'/api/radiology/dicom-instances/{item.pk}/')
        self.assertEqual(r.status_code, 204)
        self.assertFalse(DicomInstance.objects.filter(pk=item.pk).exists())
        self.assertTrue(DicomStudy.objects.filter(pk=self.study.pk).exists())  # the analysis still points to it
        self.assertFalse(Path(path).exists())

    def test_timeout_ends_as_failed(self):
        self.fake_service(job_status='running')
        r = self.run_ai()
        self.assertEqual(r.data['status'], 'failed')
        self.assertIn('No result after', r.data['error_message'])

    def test_refresh_saves_a_job_that_finished_later(self):
        pk = self.running_analysis().pk  # as if the server had restarted during the run
        self.fake_service(job_status='completed')
        self.as_(self.rad)
        r = self.client.post(f'/api/ai/analyses/{pk}/refresh/')
        self.assertEqual((r.status_code, r.data['status'], len(r.data['lesions'])), (200, 'completed', 2))
        self.assertEqual(self.client.post(f'/api/ai/analyses/{pk}/refresh/').status_code, 400)  # already done

    def test_segment_masks_replace_the_seg_file_and_keep_the_review(self):
        analysis = self.completed_analysis()
        self.review(analysis, decision='accepted')
        old_file = AIAnalysis.objects.get(pk=analysis.pk).seg_file.name
        new_seg = tiny_dicom('1.2.3.777')
        added = mock.patch.object(client, 'add_segment_masks', return_value={'status': 'queued'}).start()
        client.get_job.return_value = {'job_id': 'job1', 'status': 'completed', 'masks': {'status': 'completed'}}
        client.download.return_value = new_seg
        url = f'/api/ai/analyses/{analysis.pk}/segment-masks/'

        self.as_(self.hep)
        self.assertEqual(self.client.post(url).status_code, 403)  # radiologists only
        self.as_(self.rad)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(url)
        self.assertEqual(r.status_code, 202, r.data)
        self.assertEqual(added.call_args[0][0], 'job1')
        analysis.refresh_from_db()
        self.assertEqual(analysis.seg_series_uid, '1.2.3.777')
        self.assertNotEqual(analysis.seg_file.name, old_file)
        self.assertEqual(analysis.review_status, 'accepted')  # measurements and review untouched
        self.assertEqual(self.client.get(f'/api/ai/analyses/{analysis.pk}/').data['segment_masks']['status'], 'completed')

        client.get_job.return_value = {'job_id': 'job1', 'status': 'completed',
                                       'masks': {'status': 'failed', 'error': 'no segments'}}
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url)
        state = self.client.get(f'/api/ai/analyses/{analysis.pk}/').data['segment_masks']
        self.assertEqual((state['status'], state['error']), ('failed', 'no segments'))
        analysis.refresh_from_db()
        self.assertEqual(analysis.seg_series_uid, '1.2.3.777')  # the last good file stays

    def test_segment_masks_need_a_finished_run(self):
        pk = self.running_analysis().pk
        self.as_(self.rad)
        self.assertEqual(self.client.post(f'/api/ai/analyses/{pk}/segment-masks/').status_code, 400)

    def test_run_lost_before_reaching_the_service_fails_and_frees_the_series(self):
        lost = AIAnalysis.objects.create(study=self.study, series_instance_uid=SERIES,  # queued, never sent
                                         requested_by=self.rad.staff_profile)
        self.fake_service()
        self.as_(self.rad)
        self.assertEqual(self.client.post(f'/api/ai/analyses/{lost.pk}/refresh/').status_code, 400)  # still sending
        self.assertEqual(self.run_ai().status_code, 400)
        self.assertEqual(AIAnalysis.objects.get(pk=lost.pk).status, 'queued')  # a slow upload is left alone

        # requested before this server started: its thread died with the old server
        AIAnalysis.objects.filter(pk=lost.pk).update(created_at=services.SERVER_STARTED_AT - timedelta(seconds=1))
        r = self.client.get(self.url)
        row = next(a for a in r.data['analyses'] if a['analysis_id'] == lost.pk)
        self.assertEqual(row['status'], 'failed')
        self.assertIn('Run the analysis again', row['error_message'])
        self.assertEqual(self.run_ai().status_code, 201)

    def test_unexpected_error_in_the_background_run_ends_as_failed_with_the_reason(self):
        analysis = AIAnalysis.objects.create(study=self.study, series_instance_uid=SERIES,
                                             requested_by=self.rad.staff_profile)
        with mock.patch.object(client, 'submit', side_effect=RuntimeError('connection dropped')), \
                self.assertLogs('apps.ai_analysis.services', 'ERROR'):
            services._run_in_background(analysis.pk)
        analysis.refresh_from_db()
        self.assertEqual(analysis.status, 'failed')
        self.assertIn('RuntimeError: connection dropped', analysis.error_message)

    # ------------------------------------------------------------------ who may do what

    def test_permissions(self):
        self.fake_service()
        for user in (self.hep, self.surg, self.coord, self.pat_user, self.billing):
            with self.subTest(user=user.username):
                self.assertEqual(self.run_ai(user).status_code, 403)
        pk = self.run_ai().data['analysis_id']
        for user, code in ((self.hep, 200), (self.surg, 200), (self.pat_user, 403), (self.billing, 403)):
            with self.subTest(user=user.username):
                self.as_(user)
                self.assertEqual(self.client.get(f'/api/ai/analyses/{pk}/').status_code, code)
                self.assertEqual(self.client.get(self.url).status_code, code)
        self.as_(self.hep)
        self.assertEqual(self.client.post(f'/api/ai/analyses/{pk}/review/', {'decision': 'accepted'},
                                          format='json').status_code, 403)

    def test_radiologist_only_for_scans_they_acquired(self):
        ImagingOrder.objects.all().delete()
        self.fake_service()
        self.assertEqual(self.run_ai().status_code, 403)
        self.as_(self.rad)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    # ------------------------------------------------------------------ review

    def test_accept_confirms_the_ai_values(self):
        analysis = self.completed_analysis()
        r = self.review(analysis, decision='accepted')
        self.assertEqual(r.status_code, 200, r.data)
        analysis.refresh_from_db()
        self.assertEqual((analysis.review_status, analysis.confirmed_liver_volume_ml, analysis.reviewed_by),
                         ('accepted', Decimal('1650.4'), self.rad.staff_profile))
        for lesion in analysis.lesions.all():
            self.assertEqual((lesion.review_status, lesion.confirmed_diameter_mm), ('accepted', lesion.ai_diameter_mm))
        self.assertTrue(AuditLog.objects.filter(entity_id=str(analysis.pk), action='status_change').exists())

    def test_edit_keeps_ai_and_confirmed_values(self):
        analysis = self.completed_analysis()
        first, second = analysis.lesions.all()
        r = self.review(analysis, decision='edited', confirmed_liver_volume_ml='1600.0', note='Hilum excluded',
                        lesions=[{'lesion_id': first.pk, 'review_status': 'edited', 'confirmed_diameter_mm': '34.0'},
                                 {'lesion_id': second.pk, 'review_status': 'rejected'}])
        self.assertEqual(r.status_code, 200, r.data)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.review_status, first.ai_diameter_mm, first.confirmed_diameter_mm),
                         ('edited', Decimal('31.2'), Decimal('34.0')))
        self.assertEqual((second.review_status, second.confirmed_diameter_mm), ('rejected', None))
        self.assertEqual(r.data['confirmed_liver_volume_ml'], '1600.0')
        self.assertEqual(r.data['ai_liver_volume_ml'], '1650.4')

    def test_review_input_is_checked(self):
        analysis = self.completed_analysis()
        lesion = analysis.lesions.first()
        bad = [
            {'decision': 'rejected'},  # reason missing
            {'decision': 'maybe'},
            {'decision': 'accepted', 'confirmed_liver_volume_ml': '1500'},  # changes only with "edited"
            {'decision': 'edited', 'lesions': [{'lesion_id': lesion.pk, 'review_status': 'edited'}]},  # no diameter
            {'decision': 'edited', 'lesions': [{'lesion_id': 99999, 'review_status': 'rejected'}]},
        ]
        for data in bad:
            with self.subTest(data=data):
                self.assertEqual(self.review(analysis, **data).status_code, 400)
        r = self.review(analysis, decision='rejected', note='Wrong phase')
        self.assertEqual(r.status_code, 200)
        self.assertEqual({l.review_status for l in analysis.lesions.all()}, {'rejected'})

    def test_unfinished_analysis_cannot_be_reviewed_or_downloaded(self):
        analysis = self.running_analysis()
        self.assertEqual(self.review(analysis, decision='accepted').status_code, 400)
        self.assertEqual(self.client.get(f'/api/ai/analyses/{analysis.pk}/segmentation/').status_code, 400)
        self.assertEqual(Lesion.objects.count(), 0)


class ReportAndCdssTests(AIAnalysisBase):
    """Radiology report and the imaging-based CDSS (Milan) built on the reviewed AI result."""

    def setUp(self):
        super().setUp()
        self.report_url = f'/api/ai/studies/{self.study.pk}/report/'

    def review(self, analysis, **data):
        with self.captureOnCommitCallbacks(execute=True):   # runs the CDSS hook
            return super().review(analysis, **data)

    def write_report(self, **data):
        self.as_(self.rad)
        body = {'impression': 'Liver lesion', 'vascular_invasion': 'absent', 'extrahepatic_spread': 'absent'}
        return self.client.put(self.report_url, body | data, format='json')

    def sign(self):
        self.as_(self.rad)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.report_url + 'sign/')

    def current(self):
        return CDSSAssessment.objects.get(patient=self.other, assessment_type='liver_assessment', is_current=True)

    def classify(self, analysis, *categories):
        return [{'lesion_id': l.pk, 'lirads_category': c} for l, c in zip(analysis.lesions.all(), categories)]

    def test_finished_run_raises_review_alert_until_reviewed(self):
        analysis = self.completed_analysis()
        alert = ClinicalAlert.objects.get(patient=self.other, alert_type='review_needed')
        self.assertIn(f'#{analysis.pk}', alert.message)
        self.review(analysis, decision='accepted')
        alert.refresh_from_db()
        self.assertEqual(alert.status, 'resolved')

    def test_reviewed_and_signed_imaging_gives_milan_within(self):
        analysis = self.completed_analysis()
        r = self.review(analysis, decision='accepted', classifications=self.classify(analysis, 'LR-5', 'LR-3'))
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual([(l['lirads_category'], l['counts_as_hcc']) for l in r.data['lesions']],
                         [('LR-5', True), ('LR-3', False)])
        self.assertEqual(self.current().milan_status, 'indeterminate')   # report not signed yet
        self.assertIn('signed radiology report', self.current().results['MILAN']['missing'])

        self.assertEqual(self.write_report(lirads_category='LR-5').status_code, 200)
        r = self.sign()
        self.assertEqual((r.status_code, r.data['status']), (200, 'signed'), r.data)
        assessment = self.current()
        self.assertEqual((assessment.milan_status, assessment.analysis_id), ('within', analysis.pk))
        self.assertEqual(assessment.trigger, 'imaging')
        self.assertEqual(assessment.input_snapshot['imaging']['report']['status'], 'signed')
        self.assertIn('Within Milan criteria', assessment.recommendation)

    def test_edited_large_lesion_is_outside_milan_with_alert(self):
        analysis = self.completed_analysis()
        first, second = analysis.lesions.all()
        self.review(analysis, decision='edited', classifications=self.classify(analysis, 'LR-5'),
                    lesions=[{'lesion_id': first.pk, 'review_status': 'edited', 'confirmed_diameter_mm': '55.0'},
                             {'lesion_id': second.pk, 'review_status': 'rejected'}])
        self.write_report()
        self.sign()
        assessment = self.current()
        self.assertEqual(assessment.milan_status, 'outside')
        self.assertEqual([l['number'] for l in assessment.input_snapshot['imaging']['lesions']], [1])  # rejected left out
        self.assertTrue(ClinicalAlert.objects.filter(patient=self.other, alert_type='criteria_not_met',
                                                     status='open').exists())

    def test_rejected_result_is_not_used(self):
        analysis = self.completed_analysis()
        self.review(analysis, decision='rejected', note='Wrong phase')
        self.assertEqual(self.current().milan_status, 'indeterminate')
        self.assertIsNone(self.current().analysis_id)

    def test_old_imaging_is_used(self):
        self.study.study_date = '19970101'
        self.study.save()
        analysis = self.completed_analysis()
        self.review(analysis, decision='accepted', classifications=self.classify(analysis, 'LR-5', 'LR-3'))
        self.write_report()
        self.sign()
        self.assertEqual(self.current().milan_status, 'within')
        self.assertEqual(self.current().results['MILAN']['missing'], [])

    def test_report_rules(self):
        analysis = self.completed_analysis()
        self.assertEqual(self.sign().status_code, 400)                                  # nothing written
        self.write_report(impression='', vascular_invasion='')
        self.assertEqual(self.sign().status_code, 400)                                  # incomplete
        self.write_report()
        self.assertIn('Review the AI analysis', self.sign().data['detail'])            # AI not reviewed
        lesion = analysis.lesions.first()
        r = self.review(analysis, decision='edited', classifications=[{'lesion_id': lesion.pk, 'lirads_category': 'LR-5'}],
                        lesions=[{'lesion_id': lesion.pk, 'review_status': 'rejected'}])
        self.assertEqual(r.status_code, 400)                                            # rejected lesion classified
        self.review(analysis, decision='accepted')
        self.assertEqual(self.sign().status_code, 200)
        self.assertEqual(self.write_report(impression='Changed').status_code, 400)      # signed is final
        self.assertEqual(self.review(analysis, decision='rejected', note='late').status_code, 400)
        self.assertEqual(self.sign().status_code, 400)
        self.assertTrue(AuditLog.objects.filter(entity_type='ai_analysis.radiologyreport', action='status_change')
                        .exists())

    def test_report_permissions(self):
        self.write_report()
        for user, code in ((self.hep, 200), (self.surg, 200), (self.pat_user, 403), (self.billing, 403)):
            with self.subTest(user=user.username):
                self.as_(user)
                self.assertEqual(self.client.get(self.report_url).status_code, code)
        self.as_(self.hep)
        self.assertEqual(self.client.put(self.report_url, {'impression': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.client.post(self.report_url + 'sign/').status_code, 403)
        self.assertEqual(RadiologyReport.objects.get().radiologist, self.rad.staff_profile)


class LoadTestCtCommandTests(AIAnalysisBase):
    def test_loads_a_zip_with_the_patients_mrn(self):
        from django.core.management import CommandError, call_command
        from django.utils import timezone
        from pydicom.uid import CTImageStorage

        def ct_slice(number):
            ds = pydicom.dcmread(io.BytesIO(tiny_dicom('1.2.3.300')))
            ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
            ds.PatientID, ds.StudyInstanceUID, ds.Modality, ds.InstanceNumber = 'HCC_002', '1.2.3.4', 'CT', number
            ds.StudyDate = '19970926'
            ds.Rows = ds.Columns = 2
            ds.BitsAllocated = ds.BitsStored = 16
            ds.HighBit, ds.PixelRepresentation, ds.SamplesPerPixel = 15, 0, 1
            ds.PhotometricInterpretation = 'MONOCHROME2'
            ds.PixelData = b'\0\1' * 4
            ds['PixelData'].VR = 'OW'
            out = io.BytesIO()
            ds.save_as(out, enforce_file_format=True)
            return out.getvalue()

        source = f'{self.media}/test_ct.zip'
        with zipfile.ZipFile(source, 'w') as zf:
            for n in (1, 2):
                zf.writestr(f'slice{n}.dcm', ct_slice(n))
            zf.writestr('README.txt', 'not dicom')
        out = io.StringIO()
        call_command('load_test_ct', self.other.mrn, source, stdout=out, stderr=io.StringIO())
        self.assertIn('Loaded 2 images', out.getvalue())
        study = DicomStudy.objects.get(study_instance_uid='1.2.3.4')
        self.assertEqual((study.patient, study.uploaded_by), (self.other, self.rad))
        stored = pydicom.dcmread(study.instances.first().file.open('rb'), stop_before_pixels=True)
        self.assertEqual(stored.PatientID, self.other.mrn)
        self.assertEqual(study.study_date, timezone.localdate().strftime('%Y%m%d'))   # usable by the CDSS
        with self.assertRaisesMessage(CommandError, 'No new DICOM images loaded'):   # the same files twice
            call_command('load_test_ct', self.other.mrn, source, stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(study.instances.count(), 2)


class SimulateAiResultCommandTests(AIAnalysisBase):
    """simulate_ai_result: a stand-in result that the review, report and CDSS treat like a real one."""

    def simulate(self, *args):
        from django.core.management import call_command
        out = io.StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command('simulate_ai_result', self.other.mrn, *args, stdout=out)
        return AIAnalysis.objects.get(study=self.study, ai_job_id='simulated')

    def test_simulated_result_feeds_review_report_and_cdss(self):
        analysis = self.simulate('--lesion', '62:VII')
        self.assertEqual((analysis.status, analysis.review_status), ('completed', 'pending'))
        self.assertEqual(analysis.series_instance_uid, SERIES)   # the biggest series
        self.assertIn('SIMULATED', analysis.model_version)
        self.assertEqual([l.ai_diameter_mm for l in analysis.lesions.all()], [Decimal('62.0')])
        self.assertTrue(ClinicalAlert.objects.filter(patient=self.other, alert_type='review_needed',
                                                     status='open').exists())

        lesion = analysis.lesions.get()
        self.as_(self.rad)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(f'/api/ai/analyses/{analysis.pk}/review/', {
                'decision': 'accepted', 'classifications': [{'lesion_id': lesion.pk, 'lirads_category': 'LR-5'}]},
                format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.client.put(f'/api/ai/studies/{self.study.pk}/report/', {
            'impression': 'HCC', 'vascular_invasion': 'absent', 'extrahepatic_spread': 'absent'}, format='json')
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(f'/api/ai/studies/{self.study.pk}/report/sign/')
        self.assertEqual(r.status_code, 200, r.data)
        assessment = CDSSAssessment.objects.get(patient=self.other, assessment_type='liver_assessment',
                                                is_current=True)
        self.assertEqual((assessment.milan_status, assessment.analysis_id), ('outside', analysis.pk))

    def test_donor_simulation_has_segment_volumes_and_no_lesions(self):
        Patient.objects.filter(pk=self.other.pk).update(category='donor')
        analysis = self.simulate('--liver-volume', '1500')
        self.assertEqual(analysis.analysis_type, 'donor_volumetry')
        self.assertFalse(analysis.lesions.exists())
        self.assertAlmostEqual(sum(analysis.ai_result['segment_volumes_ml'].values()), 1500, delta=0.5)

    def test_bad_input_is_refused(self):
        from django.core.management import CommandError, call_command
        with self.assertRaises(CommandError):
            call_command('simulate_ai_result', 'NO-SUCH-MRN')
        with self.assertRaises(CommandError):
            call_command('simulate_ai_result', self.other.mrn, '--lesion', 'big')


# Couinaud segment volumes of a donor liver (sum 1640 mL); the right lobe V-VIII is 1060 mL of it.
SEGMENTS = {'I': 80, 'II': 130, 'III': 150, 'IV': 220, 'V': 230, 'VI': 250, 'VII': 280, 'VIII': 300}
DONOR_RESULT = RESULT | {'lesions': [], 'lesion_count': 0, 'segment_volumes_ml': SEGMENTS}


class DonorVolumetryTests(AIAnalysisBase):
    """AI segment volumes -> radiologist-confirmed graft / remnant split -> CDSS donor GRWR and remnant checks."""

    def setUp(self):
        super().setUp()
        Patient.objects.filter(pk=self.other.pk).update(category='donor', blood_group='O+')
        self.other.refresh_from_db()
        self.recipient = Patient.objects.create(
            first_name='Rana', last_name='Recipient', date_of_birth='1970-01-01', sex='female', phone='01001234567',
            category='recipient', blood_group='O+', weight_kg=Decimal('70'), height_cm=Decimal('165'))
        case = TransplantCase.objects.create(recipient=self.recipient, referred_by=self.hep.staff_profile,
                                             referral_date='2026-12-01', status='under_evaluation')
        self.case_donor = CaseDonor.objects.create(case=case, donor=self.other)
        self.fake_service(result=DONOR_RESULT)
        self.analysis = AIAnalysis.objects.get(pk=self.run_ai().data['analysis_id'])
        self.vol_url = f'/api/ai/analyses/{self.analysis.pk}/volumetry/'

    def accept(self, **data):
        with self.captureOnCommitCallbacks(execute=True):
            r = self.review(self.analysis, decision=data.pop('decision', 'accepted'), **data)
        self.assertEqual(r.status_code, 200, r.data)

    def confirm(self, user=None, **data):
        self.as_(user or self.rad)
        body = {'graft_type': 'right_lobe', 'graft_volume_ml': '1066.7', 'remnant_volume_ml': '583.7'} | data
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.vol_url, body, format='json')

    def donor_check(self):
        return CDSSAssessment.objects.get(case_donor=self.case_donor, is_current=True)

    def test_donor_run_proposes_the_split_after_review(self):
        self.assertEqual(self.analysis.analysis_type, 'donor_volumetry')
        self.as_(self.rad)
        before = self.client.get(self.vol_url).data
        self.assertFalse(before['reviewed'])
        self.assertEqual(before['proposals'], {})
        self.assertEqual(before['cases'][0]['case_donor'], self.case_donor.pk)

        self.accept()
        data = self.client.get(self.vol_url).data
        self.assertEqual(data['total_volume_ml'], Decimal('1650.4'))
        right = data['proposals']['right_lobe']   # 1650.4 x 1060 / 1640
        self.assertEqual((right['graft_volume_ml'], right['remnant_volume_ml']), (Decimal('1066.7'), Decimal('583.7')))
        self.assertEqual(right['remnant_percent'], Decimal('35.4'))
        left = data['proposals']['left_lateral_segment']   # II + III = 280 of 1640
        self.assertEqual(left['graft_volume_ml'] + left['remnant_volume_ml'], Decimal('1650.4'))
        self.assertIsNone(data['volumetry'])

    def test_confirmed_split_feeds_grwr_and_remnant(self):
        self.accept()
        r = self.confirm()
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['volumetry']['remnant_percent'], '35.4')
        self.assertTrue(AuditLog.objects.filter(entity_type='ai_analysis.volumetryresult', action='create').exists())

        check = self.donor_check()
        statuses = {c['code']: c['status'] for c in check.results['DONOR']['values']['checks']}
        self.assertEqual((statuses['GRWR'], statuses['REMNANT']), ('pass', 'pass'))
        self.assertEqual(check.grwr_percent, Decimal('1.5239'))    # 1066.7 g / 70 kg
        self.assertEqual(check.analysis_id, self.analysis.pk)
        self.assertEqual(check.input_snapshot['volumetry']['graft_type'], 'right_lobe')

        # a heavier recipient: borderline, then too small
        from apps.cdss.services import runner
        for weight, expected in (('150', 'borderline'), ('200', 'fail')):
            Patient.objects.filter(pk=self.recipient.pk).update(weight_kg=Decimal(weight))
            runner.run_donor(self.case_donor.pk, 'test')
            grwr = next(c for c in self.donor_check().results['DONOR']['values']['checks'] if c['code'] == 'GRWR')
            self.assertEqual(grwr['status'], expected, weight)

    def test_confirmation_is_checked(self):
        self.assertEqual(self.confirm().status_code, 400)                  # not reviewed yet
        self.accept()
        self.assertEqual(self.confirm(user=self.hep).status_code, 403)    # radiologists only
        r = self.confirm(remnant_volume_ml='400')                         # 1466.7 is not 1650.4 within 2 %
        self.assertEqual(r.status_code, 400)
        self.assertIn('2%', r.data['detail'])
        self.assertEqual(self.confirm(graft_type='whole_liver').status_code, 400)
        self.assertEqual(self.confirm(case_donor=999).status_code, 400)
        CaseDonor.objects.filter(pk=self.case_donor.pk).update(status='withdrawn')
        self.assertEqual(self.confirm().status_code, 400)                  # no open case
        self.assertFalse(VolumetryResult.objects.exists())

    def test_new_review_makes_the_split_unused_until_confirmed_again(self):
        self.accept()
        self.assertEqual(self.confirm().status_code, 200)
        self.accept(decision='edited', confirmed_liver_volume_ml='1500.0')
        grwr = next(c for c in self.donor_check().results['DONOR']['values']['checks'] if c['code'] == 'GRWR')
        self.assertEqual(grwr['status'], 'indeterminate')
        self.assertIn('confirm it again', grwr['missing'])
        self.as_(self.rad)
        self.assertTrue(self.client.get(self.vol_url).data['outdated'])

        r = self.confirm(graft_volume_ml='969.5', remnant_volume_ml='530.5')   # 1500 split again
        self.assertEqual(r.status_code, 200, r.data)
        self.assertFalse(r.data['outdated'])
        self.assertEqual(VolumetryResult.objects.count(), 1)                  # replaced, not added
        statuses = {c['code']: c['status'] for c in self.donor_check().results['DONOR']['values']['checks']}
        self.assertEqual((statuses['GRWR'], statuses['REMNANT']), ('pass', 'pass'))

    def test_no_volumetry_raises_a_missing_test_alert(self):
        from apps.cdss.services import runner
        runner.run_donor(self.case_donor.pk, 'test')
        self.assertTrue(ClinicalAlert.objects.filter(patient=self.other, alert_type='missing_test',
                                                     status='open', message__contains='confirmed volumetry').exists())


def seg_dataset(sources, number=1, per_frame_segment=True, label='Liver'):
    """A binary-like SEG of one segment, one 2 × 2 frame per source SOP instance UID (pixels stored as 8-bit)."""
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    seg = Dataset()
    seg.file_meta = meta
    seg.Modality = 'SEG'
    seg.Rows = seg.Columns = 2
    seg.NumberOfFrames = len(sources)
    seg.SamplesPerPixel, seg.PhotometricInterpretation = 1, 'MONOCHROME2'
    seg.BitsAllocated = seg.BitsStored = 8
    seg.HighBit, seg.PixelRepresentation = 7, 0
    seg.PixelData = bytes([1, 0, 0, 1]) * len(sources)
    segment = Dataset()
    segment.SegmentNumber, segment.SegmentLabel = number, label
    seg.SegmentSequence = Sequence([segment])

    def identification():
        item = Dataset()
        item.ReferencedSegmentNumber = number
        return Sequence([item])

    frames = []
    for uid in sources:
        source, derivation, group = Dataset(), Dataset(), Dataset()
        source.ReferencedSOPInstanceUID = uid
        derivation.SourceImageSequence = Sequence([source])
        group.DerivationImageSequence = Sequence([derivation])
        if per_frame_segment:
            group.SegmentIdentificationSequence = identification()
        frames.append(group)
    seg.PerFrameFunctionalGroupsSequence = Sequence(frames)
    shared = Dataset()
    if not per_frame_segment:
        shared.SegmentIdentificationSequence = identification()
    seg.SharedFunctionalGroupsSequence = Sequence([shared])
    return seg


class SegLabelmapTests(AIAnalysisBase):
    def setUp(self):
        super().setUp()
        # The SEG frames name their CT slice by SOP Instance UID: give the stored test images one.
        for item in DicomInstance.objects.filter(study=self.study, sop_instance_uid=''):
            item.sop_instance_uid = generate_uid()
            item.save(update_fields=['sop_instance_uid'])

    def test_segment_number_per_frame_or_shared(self):
        # A liver-only SEG may name its one segment in the shared functional groups instead of in each frame.
        instances = list(DicomInstance.objects.filter(study=self.study, series_instance_uid=SERIES).order_by('pk'))
        sources = [i.sop_instance_uid for i in instances]
        for per_frame in (True, False):
            with self.subTest(per_frame_segment=per_frame):
                result = services.seg_labelmap(seg_dataset(sources, per_frame_segment=per_frame), self.study, SERIES)
                self.assertEqual(result['segments'], [{'value': 1, 'label': 'Liver', 'kind': 'liver'}])
                self.assertEqual(sorted(s['instance_id'] for s in result['slices']), [i.pk for i in instances])

    def test_lesions_are_drawn_over_couinaud_segments(self):
        # Couinaud segments come after the lesions in the AI's SEG, but a lesion must stay visible over its segment.
        from pydicom.dataset import Dataset
        from pydicom.sequence import Sequence
        instance = DicomInstance.objects.filter(study=self.study, series_instance_uid=SERIES).order_by('pk').first()
        seg = seg_dataset([instance.sop_instance_uid] * 3)
        labels = {1: 'Liver', 2: 'Lesion 1', 3: 'Couinaud VII'}
        seg.SegmentSequence = Sequence([Dataset() for _ in labels])
        for item, (number, label) in zip(seg.SegmentSequence, labels.items()):
            item.SegmentNumber, item.SegmentLabel = number, label
        for group, number in zip(seg.PerFrameFunctionalGroupsSequence, labels):
            group.SegmentIdentificationSequence[0].ReferencedSegmentNumber = number
        seg.PixelData = bytes([1, 1, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0])  # liver all, lesion 1 px, segment 3 px
        result = services.seg_labelmap(seg, self.study, SERIES)
        self.assertEqual([s['kind'] for s in result['segments']], ['liver', 'lesion', 'couinaud'])
        image = np.frombuffer(zlib.decompress(base64.b64decode(result['slices'][0]['data'])), np.uint8)
        self.assertEqual(list(image), [3, 2, 3, 1])

    def test_missing_seg_file_is_a_clear_error(self):
        analysis = AIAnalysis.objects.create(study=self.study, series_instance_uid=SERIES,
                                             requested_by=self.rad.staff_profile)
        analysis.seg_file.name = 'ai/missing/seg.dcm'
        with self.assertRaisesMessage(services.AnalysisError, 'missing from storage'):
            services.labelmap(analysis)

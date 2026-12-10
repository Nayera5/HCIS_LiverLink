"""CDSS API tests: every endpoint against every role, decisions, acknowledgement, thresholds (spec §10, §13)."""
import datetime
import io

from django.core.cache import cache
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import AuditLog, User
from apps.billing.models import Service
from apps.labs.models import LabResult
from apps.radiology.models import ImagingOrder
from apps.registry.models import Patient
from apps.scheduling.models import Appointment
from apps.transplant.models import CaseDonor, TransplantCase

from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert
from .services import runner
from .test_runner import MELD_HIGH, T, add_results, make_patient, make_staff


# Send emails inline: the background email thread would lock the SQLite test database.
@override_settings(NOTIFICATION_EMAIL_ASYNC=False)
class CdssApiBase(APITestCase):
    def setUp(self):
        cache.clear()
        call_command('seed_lab_tests', stdout=io.StringIO())
        call_command('seed_cdss', stdout=io.StringIO())
        self.hep = make_staff('hep', T.HEPATOLOGIST)
        self.surgeon = make_staff('surgeon', T.TRANSPLANT_SURGEON)
        self.rad = make_staff('rad', T.RADIOLOGIST)
        self.coord = make_staff('coord', T.TRANSPLANT_COORDINATOR)
        self.admin = make_staff('admin', T.SUPER_ADMIN)
        self.billing = make_staff('billing', T.BILLING_ADMIN)
        self.patient = make_patient()
        self.pat_user = User.objects.create_user('pat', 'pat@ll.test', 'Str0ng-Pass!2026', role='patient')
        self.patient.user = self.pat_user
        self.patient.save()
        # Visibility (registry.views.patients_visible_to): hepatologists and surgeons see patients they have
        # an appointment with; radiologists see only patients whose scans they acquired.
        start = timezone.now() + datetime.timedelta(days=1)
        for doctor in (self.hep, self.surgeon):
            Appointment.objects.create(patient=self.patient, staff=doctor.staff_profile, booked_by=self.coord,
                                       appointment_type='consultation', start_time=start,
                                       end_time=start + datetime.timedelta(minutes=30))
            start += datetime.timedelta(hours=1)
        self.ct = Service.objects.create(code='IMG-CT-CDSS', name='CT abdomen', category='imaging', price=100)
        ImagingOrder.objects.create(patient=self.patient, ordered_by=self.hep.staff_profile, billing_service=self.ct,
                                    clinical_indication='Liver CT', status=ImagingOrder.Status.ACQUIRED,
                                    acquired_by=self.rad.staff_profile)
        add_results(self.patient, self.hep, {**MELD_HIGH, '1742-6': 300})
        self.assessment, _ = runner.run_liver(self.patient.pk, 'test')

    def as_(self, user):
        self.client.force_authenticate(user)
        return self.client

    @property
    def everyone(self):
        return {'hepatologist': self.hep, 'surgeon': self.surgeon, 'radiologist': self.rad,
                'coordinator': self.coord, 'super_admin': self.admin, 'billing_admin': self.billing,
                'patient': self.pat_user}


class RolePermissionTests(CdssApiBase):
    def test_read_endpoints_by_role(self):
        pid, aid = self.patient.pk, self.assessment.pk
        urls = [f'/api/cdss/patients/{pid}/summary/', f'/api/cdss/patients/{pid}/assessments/',
                f'/api/cdss/assessments/{aid}/', '/api/cdss/alerts/', '/api/cdss/alerts/count/']
        allowed = {'hepatologist', 'surgeon', 'radiologist', 'coordinator'}
        for role, user in self.everyone.items():
            for url in urls:
                code = self.as_(user).get(url).status_code
                self.assertEqual(code, 200 if role in allowed else 403, (role, url))

    def test_patient_gets_403_everywhere(self):
        client = self.as_(self.pat_user)
        pid, aid = self.patient.pk, self.assessment.pk
        alert = ClinicalAlert.objects.first()
        for method, url in [('get', f'/api/cdss/patients/{pid}/summary/'),
                            ('post', f'/api/cdss/patients/{pid}/assessments/run/'),
                            ('post', f'/api/cdss/assessments/{aid}/decision/'),
                            ('post', f'/api/cdss/alerts/{alert.pk}/acknowledge/'),
                            ('get', '/api/cdss/thresholds/'), ('patch', '/api/cdss/thresholds/')]:
            self.assertEqual(getattr(client, method)(url, {}, format='json').status_code, 403, url)

    def test_run_and_decide_only_doctors(self):
        url = f'/api/cdss/patients/{self.patient.pk}/assessments/run/'
        for role, user in self.everyone.items():
            code = self.as_(user).post(url, {}, format='json').status_code
            self.assertEqual(code, 200 if role in ('hepatologist', 'surgeon') else 403, role)
        for user in (self.rad, self.coord, self.admin):
            r = self.as_(user).post(f'/api/cdss/assessments/{self.assessment.pk}/decision/',
                                    {'decision': 'accepted'}, format='json')
            self.assertEqual(r.status_code, 403)

    def test_thresholds_only_super_admin(self):
        for role, user in self.everyone.items():
            self.assertEqual(self.as_(user).get('/api/cdss/thresholds/').status_code,
                             200 if role == 'super_admin' else 403, role)

    def test_doctor_without_appointment_cannot_see_patient(self):
        other = make_patient(first_name='Other')
        r = self.as_(self.hep).get(f'/api/cdss/patients/{other.pk}/summary/')
        self.assertEqual(r.status_code, 404)

    def test_radiologist_sees_only_scanned_patients(self):
        # An appointment does not give a radiologist access; only a scan they acquired does.
        other = make_patient(first_name='Other')
        start = timezone.now() + datetime.timedelta(days=2)
        Appointment.objects.create(patient=other, staff=self.rad.staff_profile, booked_by=self.coord,
                                   appointment_type='consultation', start_time=start,
                                   end_time=start + datetime.timedelta(minutes=30))
        self.assertEqual(self.as_(self.rad).get(f'/api/cdss/patients/{other.pk}/summary/').status_code, 404)
        self.assertEqual(self.as_(self.rad).get(f'/api/cdss/patients/{self.patient.pk}/summary/').status_code, 200)


class SummaryAndDetailTests(CdssApiBase):
    def test_summary_contents_and_audit(self):
        r = self.as_(self.hep).get(f'/api/cdss/patients/{self.patient.pk}/summary/')
        self.assertEqual(r.data['disclaimer'], 'Decision support only. Clinical judgment applies.')
        self.assertEqual(r.data['patient']['mrn'], self.patient.mrn)
        self.assertEqual(r.data['assessments'][0]['meld_na_score'], 28)
        self.assertEqual(len(r.data['labs']['1975-2']['points']), 1)
        self.assertTrue(r.data['alerts'])
        self.assertTrue(r.data['can_decide'])
        self.assertTrue(AuditLog.objects.filter(entity_type='cdss.cdssassessment', action='view',
                                                patient=self.patient).exists())

    def test_detail_has_inputs_thresholds_and_sources(self):
        r = self.as_(self.rad).get(f'/api/cdss/assessments/{self.assessment.pk}/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('thresholds', r.data['input_snapshot'])
        self.assertIn('explanation', r.data['results']['MELD'])
        self.assertIn('MELD', r.data['sources'])
        self.assertEqual(r.data['ruleset_version'], runner.RULESET_VERSION)

    def test_manual_run_with_dialysis_is_audited(self):
        r = self.as_(self.hep).post(f'/api/cdss/patients/{self.patient.pk}/assessments/run/',
                                    {'dialysis_twice_past_week': True}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data[0]['results']['MELD']['values']['dialysis'])
        self.assertTrue(AuditLog.objects.filter(entity_type='cdss.cdssassessment', action='create').exists())


class DecisionTests(CdssApiBase):
    def url(self, assessment=None):
        return f'/api/cdss/assessments/{(assessment or self.assessment).pk}/decision/'

    def test_override_requires_reason_and_is_audited(self):
        client = self.as_(self.hep)
        self.assertEqual(client.post(self.url(), {'decision': 'overridden'}, format='json').status_code, 400)
        r = client.post(self.url(), {'decision': 'overridden', 'decision_reason': 'Recent dialysis not captured.'},
                        format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['decided_by_name'], 'Hep Staff')
        log = AuditLog.objects.get(entity_type='cdss.cdssassessment', action='status_change')
        self.assertEqual(log.reason, 'Recent dialysis not captured.')
        self.assertEqual(log.changes['decision']['to'], 'overridden')

    def test_accept_without_reason_then_second_decision_409(self):
        client = self.as_(self.surgeon)
        self.assertEqual(client.post(self.url(), {'decision': 'accepted'}, format='json').status_code, 200)
        self.assertEqual(client.post(self.url(), {'decision': 'accepted'}, format='json').status_code, 409)

    def test_only_current_assessment_can_be_decided(self):
        add_results(self.patient, self.hep, {'1975-2': 6.0})
        runner.run_liver(self.patient.pk, 'test')
        r = self.as_(self.hep).post(self.url(), {'decision': 'accepted'}, format='json')
        self.assertEqual(r.status_code, 409)

    def test_donor_assessment_can_be_viewed_and_decided_through_visible_recipient_case(self):
        donor = make_patient(category='donor', first_name='Donor')
        case = TransplantCase.objects.create(
            recipient=self.patient,
            referred_by=self.hep.staff_profile,
            referral_date=timezone.localdate(),
        )
        case_donor = CaseDonor.objects.create(case=case, donor=donor)
        assessment, _ = runner.run_donor(case_donor.pk, 'test')
        client = self.as_(self.hep)

        detail = client.get(f'/api/cdss/assessments/{assessment.pk}/')
        self.assertEqual(detail.status_code, 200, detail.data)
        response = client.post(self.url(assessment), {'decision': 'accepted'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['decision'], 'accepted')


class AlertApiTests(CdssApiBase):
    def test_acknowledge_does_not_resolve(self):
        alert = ClinicalAlert.objects.get(alert_type='abnormal_lab', details__order_id__isnull=False,
                                          message__contains='ALT')
        r = self.as_(self.hep).post(f'/api/cdss/alerts/{alert.pk}/acknowledge/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['status'], 'acknowledged')
        self.assertEqual(self.as_(self.hep).post(f'/api/cdss/alerts/{alert.pk}/acknowledge/').status_code, 409)
        self.assertTrue(AuditLog.objects.filter(entity_type='cdss.clinicalalert', action='status_change').exists())

    def test_coordinator_only_missing_test_alerts(self):
        lab_alert = ClinicalAlert.objects.filter(alert_type='abnormal_lab').first()
        self.assertEqual(self.as_(self.coord).post(f'/api/cdss/alerts/{lab_alert.pk}/acknowledge/').status_code, 403)
        missing = ClinicalAlert.objects.create(patient=self.patient, alert_type='missing_test', severity='info',
                                               message='Echo pending', rule_code='MISSING_TEST', dedup_key='x:1')
        self.assertEqual(self.as_(self.coord).post(f'/api/cdss/alerts/{missing.pk}/acknowledge/').status_code, 200)
        self.assertEqual(self.as_(self.rad).post(f'/api/cdss/alerts/{missing.pk}/acknowledge/').status_code, 403)

    def test_inbox_filters_and_count(self):
        client = self.as_(self.hep)
        total = client.get('/api/cdss/alerts/').data['count']
        self.assertEqual(client.get('/api/cdss/alerts/count/').data['count'], total)
        warnings = client.get('/api/cdss/alerts/?severity=warning').data
        self.assertTrue(all(a['severity'] == 'warning' for a in warnings['results']))
        self.assertEqual(client.get('/api/cdss/alerts/?status=resolved').data['count'], 0)
        self.assertEqual(client.get(f'/api/cdss/alerts/?patient={self.patient.pk}').data['count'], total)


class ThresholdApiTests(CdssApiBase):
    def test_change_is_validated_audited_and_reruns(self):
        client = self.as_(self.admin)
        bad = client.patch('/api/cdss/thresholds/', {'values': {'min_grwr_borderline': '0.9'}}, format='json')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('min_grwr_borderline', bad.data['values'])
        self.assertEqual(client.patch('/api/cdss/thresholds/', {'values': {'nope': '1'}}, format='json')
                         .status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            r = client.patch('/api/cdss/thresholds/', {'values': {'meld_high_alert': '30'}}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(CDSSThreshold.objects.get(rule_name='meld_high_alert').value, 30)
        log = AuditLog.objects.get(entity_type='cdss.cdssthreshold')
        self.assertEqual(log.changes, {'meld_high_alert': {'from': 15.0, 'to': 30.0}})
        new = CDSSAssessment.objects.get(patient=self.patient, is_current=True)
        self.assertNotEqual(new.pk, self.assessment.pk)
        self.assertEqual(new.trigger, 'threshold_change')
        history = client.get('/api/cdss/thresholds/history/').data
        self.assertEqual(history[0]['changes']['meld_high_alert']['to'], 30.0)


class DemoEndToEndTests(CdssApiBase):
    """seed_cdss --demo, then the full flow through the API: summary, alerts, decision, donor comparison."""

    def seed_demo(self):
        call_command('seed_cdss', '--demo', stdout=io.StringIO())

    def test_demo_flow(self):
        self.seed_demo()
        counts = (Patient.objects.count(), LabResult.objects.count(), CDSSAssessment.objects.count(),
                  ClinicalAlert.objects.count())
        self.seed_demo()   # rerunning adds nothing
        self.assertEqual(counts, (Patient.objects.count(), LabResult.objects.count(),
                                  CDSSAssessment.objects.count(), ClinicalAlert.objects.count()))

        high = Patient.objects.get(national_id='99000000000001')
        coord = self.as_(self.coord)   # coordinators see every patient, doctors only their own (one shared client)
        summary = coord.get(f'/api/cdss/patients/{high.pk}/summary/').json()
        liver = next(a for a in summary['assessments'] if a['assessment_type'] == 'liver_assessment')
        self.assertEqual(liver['meld_na_score'], 28)
        self.assertGreaterEqual(len(summary['alerts']), 1)
        self.assertFalse(summary['can_decide'])   # coordinators may not decide

        alerts = coord.get('/api/cdss/alerts/', {'patient': high.pk}).json()['results']
        self.assertIn('rising_afp', {a['alert_type'] for a in alerts})
        self.assertGreaterEqual(coord.get('/api/cdss/alerts/count/').json()['count'], len(alerts))

        # The hepatologist needs an appointment with the demo patient to see it.
        start = timezone.now() + datetime.timedelta(days=2)
        Appointment.objects.create(patient=high, staff=self.hep.staff_profile, booked_by=self.coord,
                                   appointment_type='consultation', start_time=start,
                                   end_time=start + datetime.timedelta(minutes=30))
        response = self.as_(self.hep).post(f'/api/cdss/assessments/{liver["id"]}/decision/',
                                           {'decision': 'accepted'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['decision'], 'accepted')

        case = TransplantCase.objects.get(recipient__national_id='99000000000002')
        url = f'/api/cdss/cases/{case.pk}/donor-comparison/'
        self.assertEqual(self.client.get(url).status_code, 404)   # still the hepatologist: not their patient
        rows = self.as_(self.coord).get(url).json()['donors']
        by_donor = {row['donor_name'].split()[-1]: row['checks'] for row in rows}
        self.assertEqual(by_donor['DonorA']['ABO']['status'], 'fail')   # A+ donor, O+ recipient
        self.assertEqual(by_donor['DonorO']['AGE']['status'], 'fail')   # 60 years old, maximum 55
        self.assertEqual(by_donor['DonorO']['ABO']['status'], 'pass')
        self.assertEqual(by_donor['DonorO']['GRWR']['status'], 'indeterminate')   # no volumetry yet

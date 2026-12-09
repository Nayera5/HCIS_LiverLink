"""CDSS integration tests: collectors, runner, alert reconciliation, hooks (spec §13 behaviour)."""
import datetime
import io
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Staff, User
from apps.labs import services as lab_services
from apps.labs.models import LabOrder, LabResult, LabTest
from apps.notifications.models import Notification
from apps.registry.models import Patient
from apps.transplant.models import CaseDonor, ChecklistItem, TransplantCase

from .engine import units
from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert
from .services import daily, runner

PW = 'Str0ng-Pass!2026'
T = Staff.JobTitle


def make_staff(username, job_title):
    user = User.objects.create_user(username, f'{username}@ll.test', PW, role=Staff.role_for_job_title(job_title),
                                    first_name=username.title(), last_name='Staff')
    Staff.objects.create(user=user, job_title=job_title)
    return user


def make_patient(category='liver_patient', **over):
    data = dict(first_name='Hoda', last_name='Salem', date_of_birth=datetime.date(1970, 1, 1), sex='female',
                phone='01001234567', category=category, blood_group='A+', weight_kg=Decimal('70'),
                height_cm=Decimal('165'))
    data.update(over)
    return Patient.objects.create(**data)


def add_results(patient, doctor, values, when=None):
    """values: {LOINC code: value}. Creates one order and records every result (hooks run on commit)."""
    order = LabOrder.objects.create(patient=patient, ordered_by=doctor.staff_profile)
    for code, value in values.items():
        result = LabResult.objects.create(lab_order=order, lab_test=LabTest.objects.get(code=code))
        lab_services.record_result(result, Decimal(str(value)), result_time=when or timezone.now())
    return order


MELD_HIGH = {units.BILI_T: 4.0, units.INR: 1.8, units.CREAT: 1.9, units.NA: 130, units.ALB: 2.5}


# Send emails inline: the background email thread would lock the SQLite test database.
@override_settings(NOTIFICATION_EMAIL_ASYNC=False)
class CdssTestBase(TestCase):
    def setUp(self):
        call_command('seed_lab_tests', stdout=io.StringIO())
        call_command('seed_cdss', stdout=io.StringIO())
        self.doctor = make_staff('hep', T.HEPATOLOGIST)
        self.coord = make_staff('coord', T.TRANSPLANT_COORDINATOR)
        self.patient = make_patient()

    def current(self, patient=None, kind=CDSSAssessment.AssessmentType.LIVER):
        return CDSSAssessment.objects.get(patient=patient or self.patient, assessment_type=kind, is_current=True)

    def make_case(self, status='under_evaluation'):
        return TransplantCase.objects.create(recipient=self.patient, referred_by=self.doctor.staff_profile,
                                             coordinator=self.coord.staff_profile, status=status,
                                             referral_date=datetime.date.today())


class RunnerTests(CdssTestBase):
    def test_meld_assessment_and_traceability(self):
        add_results(self.patient, self.doctor, MELD_HIGH)
        assessment, created = runner.run_liver(self.patient.pk, 'test')
        self.assertTrue(created)
        self.assertEqual((assessment.meld_score, assessment.meld_na_score), (24, 28))
        self.assertEqual(assessment.results['MELD']['values']['meld3'], 30)
        self.assertEqual(assessment.milan_status, 'indeterminate')   # no imaging module yet
        self.assertEqual(assessment.ruleset_version, runner.RULESET_VERSION)
        self.assertEqual(assessment.input_snapshot['thresholds']['meld_high_alert'], 15.0)
        self.assertEqual(len(assessment.input_snapshot['labs'][units.BILI_T]), 1)
        self.assertIn('MELD 28', assessment.recommendation)
        self.assertIsNone(assessment.decision)

    def test_same_inputs_create_no_duplicates(self):
        add_results(self.patient, self.doctor, {**MELD_HIGH, units.ALT: 300})
        first, _ = runner.run_liver(self.patient.pk, 'test')
        alerts = ClinicalAlert.objects.count()
        second, created = runner.run_liver(self.patient.pk, 'test')
        self.assertFalse(created)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(CDSSAssessment.objects.count(), 1)
        self.assertEqual(ClinicalAlert.objects.count(), alerts)

    def test_new_data_creates_new_assessment_and_decided_one_survives(self):
        add_results(self.patient, self.doctor, MELD_HIGH)
        first, _ = runner.run_liver(self.patient.pk, 'test')
        first.decision, first.decision_reason = 'accepted', 'Agree.'
        first.decided_by, first.decided_at = self.doctor.staff_profile, timezone.now()
        first.save()
        add_results(self.patient, self.doctor, {units.BILI_T: 6.0})
        second, created = runner.run_liver(self.patient.pk, 'test')
        self.assertTrue(created)
        first.refresh_from_db()
        self.assertFalse(first.is_current)
        self.assertEqual(first.decision, 'accepted')
        self.assertIsNone(second.decision)
        first.recommendation = 'changed'
        with self.assertRaises(PermissionError):
            first.save()
        with self.assertRaises(PermissionError):
            first.delete()

    def test_stale_labs_create_new_assessment_with_missing_alert(self):
        add_results(self.patient, self.doctor, MELD_HIGH)
        runner.run_liver(self.patient.pk, 'test')
        later = timezone.now() + timedelta(days=31)
        stale, created = runner.run_liver(self.patient.pk, 'daily', now=later)
        self.assertTrue(created)
        self.assertIsNone(stale.meld_score)
        self.assertEqual(stale.results['MELD']['status'], 'indeterminate')
        self.assertTrue(ClinicalAlert.objects.filter(alert_type='missing_test', status='open',
                                                     rule_code='MELD').exists())

    def test_threshold_change_creates_new_assessment(self):
        add_results(self.patient, self.doctor, MELD_HIGH)
        runner.run_liver(self.patient.pk, 'test')
        CDSSThreshold.objects.filter(rule_name='meld_high_alert').update(value=30)
        runs, created = daily.rerun_all('threshold_change')
        self.assertEqual((runs, created), (1, 1))
        self.assertEqual(self.current().results['MELD']['status'], 'pass')
        self.assertNotIn('MELD 28', self.current().recommendation)

    def test_dialysis_entry_is_reused_then_expires(self):
        add_results(self.patient, self.doctor, MELD_HIGH)
        entry = {'value': True, 'entered_at': timezone.now().isoformat(), 'entered_by': 1}
        with_dialysis, _ = runner.run_liver(self.patient.pk, 'manual', dialysis=entry)
        self.assertTrue(with_dialysis.results['MELD']['values']['dialysis'])
        reused, created = runner.run_liver(self.patient.pk, 'test')
        self.assertFalse(created)
        expired, created = runner.run_liver(self.patient.pk, 'daily', now=timezone.now() + timedelta(days=8))
        self.assertTrue(created)
        self.assertIsNone(expired.input_snapshot['dialysis'])

    def test_donor_category_gets_no_liver_assessment(self):
        donor = make_patient(category='donor', first_name='Omar', national_id=None)
        self.assertEqual(runner.run_for_patient(donor.pk, 'test'), [])


class AlertTests(CdssTestBase):
    def test_critical_lab_alert_notifies_and_resolves(self):
        case = self.make_case()
        add_results(self.patient, self.doctor, {units.NA: 115})
        runner.run_liver(self.patient.pk, 'test')
        alert = ClinicalAlert.objects.get(alert_type='abnormal_lab')
        self.assertEqual(alert.severity, 'critical')
        notes = Notification.objects.filter(type='clinical_alert')
        self.assertEqual({n.user_id for n in notes}, {self.doctor.pk, self.coord.pk})
        self.assertNotIn('115', notes.first().message)          # no clinical values
        self.assertIn(self.patient.mrn, notes.first().message)
        self.assertFalse(Notification.objects.filter(type='clinical_alert', channel='email').exists())

        add_results(self.patient, self.doctor, {units.NA: 138}, when=timezone.now() + timedelta(minutes=5))
        runner.run_liver(self.patient.pk, 'test')
        alert.refresh_from_db()
        self.assertEqual(alert.status, 'resolved')
        self.assertTrue(alert.needs_attention)   # critical and never acknowledged: stays visible
        self.assertIsNotNone(case)

    def test_acknowledged_alert_is_not_duplicated(self):
        add_results(self.patient, self.doctor, {units.ALT: 300, units.AST: 200})
        runner.run_liver(self.patient.pk, 'test')
        alert = ClinicalAlert.objects.get(alert_type='abnormal_lab')
        self.assertEqual(alert.severity, 'warning')
        alert.status, alert.acknowledged_at = 'acknowledged', timezone.now()
        alert.save()
        add_results(self.patient, self.doctor, MELD_HIGH)   # unrelated new data
        runner.run_liver(self.patient.pk, 'test')
        alert.refresh_from_db()
        self.assertEqual(alert.status, 'acknowledged')
        self.assertEqual(ClinicalAlert.objects.filter(dedup_key=alert.dedup_key).count(), 1)

    def test_missing_checklist_items_alert_without_notification(self):
        case = self.make_case()
        item = ChecklistItem.objects.create(case=case, patient=self.patient, item_name='Echocardiogram',
                                            item_type='consultation')
        runner.run_liver(self.patient.pk, 'test')
        alert = ClinicalAlert.objects.get(rule_code='MISSING_TEST')
        self.assertEqual(alert.alert_type, 'missing_test')
        self.assertFalse(Notification.objects.filter(type='clinical_alert').exists())
        item.mark_done()
        runner.run_liver(self.patient.pk, 'test')
        alert.refresh_from_db()
        self.assertEqual(alert.status, 'resolved')

    def test_rising_and_high_afp(self):
        add_results(self.patient, self.doctor, {units.AFP: 40}, when=timezone.now() - timedelta(days=10))
        add_results(self.patient, self.doctor, {units.AFP: 1200})
        assessment, _ = runner.run_liver(self.patient.pk, 'test')
        kinds = set(ClinicalAlert.objects.values_list('rule_code', 'severity'))
        self.assertIn(('AFP_ABSOLUTE', 'critical'), kinds)
        self.assertIn(('AFP_RISING', 'warning'), kinds)
        self.assertIn('AFP exceeds the transplant threshold', assessment.recommendation)


class DonorRunTests(CdssTestBase):
    def setUp(self):
        super().setUp()
        self.case = self.make_case()
        self.donor = make_patient(category='donor', first_name='Omar', sex='male', blood_group='B+',
                                  date_of_birth=datetime.date(1990, 5, 5))
        self.case_donor = CaseDonor.objects.create(case=self.case, donor=self.donor)

    def test_donor_check_without_imaging(self):
        assessment, created = runner.run_donor(self.case_donor.pk, 'test')
        self.assertTrue(created)
        self.assertEqual(assessment.patient, self.donor)
        self.assertEqual((assessment.case, assessment.case_donor), (self.case, self.case_donor))
        self.assertEqual(assessment.results['DONOR']['status'], 'fail')   # B -> A incompatible
        self.assertIsNone(assessment.grwr_percent)
        self.assertIn('Does not meet: ABO', assessment.recommendation)
        self.assertTrue(ClinicalAlert.objects.filter(rule_code='DONOR', alert_type='criteria_not_met').exists())

    def test_withdrawn_donor_is_retired(self):
        runner.run_donor(self.case_donor.pk, 'test')
        self.case_donor.status = CaseDonor.Status.WITHDRAWN
        self.case_donor.save()
        runner.run_donor(self.case_donor.pk, 'test')
        self.assertFalse(CDSSAssessment.objects.filter(case_donor=self.case_donor, is_current=True).exists())
        self.assertFalse(ClinicalAlert.objects.filter(rule_code='DONOR').exclude(status='resolved').exists())

    def test_recipient_change_reruns_donor_check(self):
        runner.run_donor(self.case_donor.pk, 'test')
        self.patient.blood_group = 'AB+'
        self.patient.save()
        runner.run_for_patient(self.patient.pk, 'patient_update')
        current = self.current(self.donor, CDSSAssessment.AssessmentType.DONOR)
        abo = [c for c in current.results['DONOR']['values']['checks'] if c['code'] == 'ABO'][0]
        self.assertEqual(abo['status'], 'pass')


class HookTests(CdssTestBase):
    def test_lab_result_hook_runs_after_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            add_results(self.patient, self.doctor, MELD_HIGH)
        self.assertEqual(self.current().meld_na_score, 28)

    def test_runner_error_does_not_break_lab_save(self):
        with mock.patch('apps.cdss.services.runner.run_liver', side_effect=RuntimeError('boom')), \
                self.assertLogs('apps.cdss.services.hooks', level='ERROR'), \
                self.captureOnCommitCallbacks(execute=True):
            order = add_results(self.patient, self.doctor, {units.ALT: 30})
        order.refresh_from_db()
        self.assertEqual(order.status, 'resulted')
        self.assertFalse(CDSSAssessment.objects.exists())

"""CDSS tests: the formulas (rules.py) and the API."""
import datetime
from decimal import Decimal

from django.core.cache import cache
from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import AuditLog, Staff, User
from apps.labs.models import LabOrder, LabResult, LabTest
from apps.registry.models import Patient

from . import rules
from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert

PW = 'Str0ng-Pass!2026'
T = Staff.JobTitle


class MeldFormulaTests(SimpleTestCase):
    def test_all_normal_gives_minimum_score(self):
        self.assertEqual(rules.meld(1, 1, 1), 6)

    def test_values_below_one_count_as_one(self):
        self.assertEqual(rules.meld(Decimal('0.4'), Decimal('0.9'), Decimal('0.6')), 6)

    def test_known_example(self):
        # 10 x (0.957 ln 1.2 + 0.378 ln 2 + 1.120 ln 1.5 + 0.643) = 15.3
        self.assertEqual(rules.meld(2, 1.5, 1.2), 15)

    def test_dialysis_sets_creatinine_to_four(self):
        self.assertEqual(rules.meld(1, 1, 1, on_dialysis=True), 20)
        self.assertEqual(rules.meld(1, 1, 9), 20)  # creatinine capped at 4.0

    def test_capped_at_40(self):
        self.assertEqual(rules.meld(30, 4, 3), 40)

    def test_meld_na_adds_low_sodium(self):
        # 15.3 + 1.32 x 7 - 0.033 x 15.3 x 7 = 21.0
        self.assertEqual(rules.meld_na(2, 1.5, 1.2, 130), 21)

    def test_meld_na_clamps_sodium(self):
        self.assertEqual(rules.meld_na(2, 1.5, 1.2, 140), 15)  # 140 -> 137: no change
        self.assertEqual(rules.meld_na(2, 1.5, 1.2, 110), rules.meld_na(2, 1.5, 1.2, 125))

    def test_meld_na_only_above_11(self):
        self.assertEqual(rules.meld_na(1, 1, 1, 125), 6)


class AlertRuleTests(SimpleTestCase):
    def test_lab_alerts(self):
        alerts = rules.lab_alerts([
            {'name': 'ALT', 'value': 30.0, 'unit': 'U/L', 'flag': 'normal'},
            {'name': 'Bilirubin', 'value': 3.0, 'unit': 'mg/dL', 'flag': 'high'},
            {'name': 'Sodium', 'value': 118.0, 'unit': 'mmol/L', 'flag': 'critical'},
        ])
        self.assertEqual([(a['alert_type'], a['severity']) for a in alerts],
                         [('abnormal_lab', 'warning'), ('abnormal_lab', 'critical')])
        self.assertEqual(alerts[0]['message'], 'Bilirubin is high: 3 mg/dL')

    def test_afp(self):
        self.assertEqual(rules.afp_alerts([], 15, 1000), [])
        self.assertEqual(rules.afp_alerts([5, 12], 15, 1000), [])            # rose by 7: fine
        rising = rules.afp_alerts([5, 40], 15, 1000)
        self.assertEqual([a['severity'] for a in rising], ['warning'])
        critical = rules.afp_alerts([1200], 15, 1000)
        self.assertEqual([a['severity'] for a in critical], ['critical'])

    def test_missing_tests(self):
        alerts = rules.missing_test_alerts(['INR'], ['Hepatitis B panel'])
        self.assertEqual([a['severity'] for a in alerts], ['warning', 'info'])

    def test_recommendation(self):
        self.assertIn('consider referral', rules.recommendation(18, 21, 15, []))
        self.assertIn('continue monitoring', rules.recommendation(8, 9, 15, []))
        self.assertIn('MELD 18', rules.recommendation(18, None, 15, []))
        self.assertIn('could not be calculated', rules.recommendation(None, None, 15, []))


def make_staff(username, job_title):
    user = User.objects.create_user(username, f'{username}@lh.test', PW, role=Staff.role_for_job_title(job_title),
                                    first_name=username.title(), last_name='Staff')
    Staff.objects.create(user=user, job_title=job_title)
    return user


class CDSSApiTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.doctor = make_staff('doc', T.HEPATOLOGIST)
        self.radiologist = make_staff('rad', T.RADIOLOGIST)
        self.admin = make_staff('admin', T.SUPER_ADMIN)
        self.billing = make_staff('bill', T.BILLING_ADMIN)
        self.patient = Patient.objects.create(first_name='Hoda', last_name='Salem', sex='female',
                                              date_of_birth=datetime.date(1965, 1, 1), phone='01001234567',
                                              category='liver_patient')
        self.tests = {code: LabTest.objects.create(code=code, name=name, unit=unit, normal_min=lo, normal_max=hi,
                                                   critical_min=cmin)
                      for code, name, unit, lo, hi, cmin in [
                          ('1975-2', 'Total bilirubin', 'mg/dL', Decimal('0.1'), Decimal('1.2'), None),
                          ('6301-6', 'INR', '', Decimal('0.8'), Decimal('1.1'), None),
                          ('2160-0', 'Creatinine', 'mg/dL', Decimal('0.6'), Decimal('1.3'), None),
                          ('2951-2', 'Sodium', 'mmol/L', 135, 145, 120),
                          ('1834-1', 'AFP (Alpha-fetoprotein)', 'ng/mL', 0, 10, None),
                      ]}
        self.url = f'/api/cdss/patients/{self.patient.pk}/assessments/'

    def add_results(self, values, days_ago=0):
        """values: {loinc_code: value}. One lab order, all results already in."""
        order = LabOrder.objects.create(patient=self.patient, ordered_by=self.doctor.staff_profile,
                                        status=LabOrder.Status.RESULTED)
        when = timezone.now() - datetime.timedelta(days=days_ago)
        for code, value in values.items():
            test = self.tests[code]
            LabResult.objects.create(lab_order=order, lab_test=test, value=Decimal(str(value)),
                                     flag=test.compute_flag(Decimal(str(value))), result_time=when)

    def run_assessment(self, **body):
        self.client.force_authenticate(self.doctor)
        r = self.client.post(self.url, body, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        return r.data

    def test_thresholds_seeded(self):
        self.assertEqual(CDSSThreshold.objects.get(rule_name='min_grwr').value, Decimal('0.8'))
        self.assertEqual(CDSSThreshold.objects.count(), 8)

    def test_assessment_uses_latest_results(self):
        self.add_results({'1975-2': 9, '6301-6': 3, '2160-0': 3, '2951-2': 125}, days_ago=10)  # older: ignored
        self.add_results({'1975-2': 2, '6301-6': 1.5, '2160-0': 1.2, '2951-2': 130})
        data = self.run_assessment()
        self.assertEqual((data['meld_score'], data['meld_na_score']), (15, 21))
        self.assertEqual(data['inputs']['1975-2']['value'], 2.0)
        self.assertIn('consider referral', data['recommendation'])
        self.assertEqual(data['assessment_type'], 'liver_assessment')
        self.assertTrue(AuditLog.objects.filter(entity_type='cdss.cdssassessment', action='create').exists())

    def test_dialysis_flag(self):
        self.add_results({'1975-2': 1, '6301-6': 1, '2160-0': 1, '2951-2': 140})
        self.assertEqual(self.run_assessment(on_dialysis=True)['meld_score'], 20)

    def test_missing_meld_input_raises_alert(self):
        self.add_results({'1975-2': 1, '2160-0': 1})
        data = self.run_assessment()
        self.assertIsNone(data['meld_score'])
        self.assertTrue(any(a['alert_type'] == 'missing_test' and 'INR' in a['message'] for a in data['alerts']))

    def test_abnormal_and_afp_alerts_without_duplicates(self):
        self.add_results({'1834-1': 5}, days_ago=30)
        self.add_results({'1975-2': 3, '6301-6': 1, '2160-0': 1, '2951-2': 118, '1834-1': 40})
        data = self.run_assessment()
        kinds = sorted((a['alert_type'], a['severity']) for a in data['alerts'])
        self.assertIn(('abnormal_lab', 'critical'), kinds)   # sodium 118
        self.assertIn(('abnormal_lab', 'warning'), kinds)    # bilirubin 3
        self.assertIn(('rising_afp', 'warning'), kinds)      # 5 -> 40
        count = ClinicalAlert.objects.count()
        self.run_assessment()  # same data: no new alerts
        self.assertEqual(ClinicalAlert.objects.count(), count)

    def test_permissions(self):
        for user in (self.radiologist, self.admin, self.billing):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.post(self.url, {}, format='json').status_code, 403)
        self.client.force_authenticate(self.radiologist)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        for user in (self.admin, self.billing):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_decision_override_needs_reason(self):
        self.add_results({'1975-2': 2, '6301-6': 1.5, '2160-0': 1.2, '2951-2': 130})
        pk = self.run_assessment()['id']
        url = f'/api/cdss/assessments/{pk}/decide/'
        r = self.client.post(url, {'decision': 'overridden'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.client.post(url, {'decision': 'overridden', 'decision_reason': 'Recent GI bleed; recheck labs.'},
                             format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['decided_by'], self.doctor.staff_profile.pk)
        self.assertEqual(self.client.post(url, {'decision': 'accepted'}, format='json').status_code, 400)
        log = AuditLog.objects.get(entity_type='cdss.cdssassessment', action='update')
        self.assertEqual(log.reason, 'Recent GI bleed; recheck labs.')

    def test_alert_acknowledge_and_resolve(self):
        self.add_results({'1975-2': 3, '6301-6': 1, '2160-0': 1, '2951-2': 140})
        self.run_assessment()
        alert = ClinicalAlert.objects.get(alert_type='abnormal_lab')
        self.client.force_authenticate(self.radiologist)
        r = self.client.post(f'/api/cdss/alerts/{alert.pk}/acknowledge/')
        self.assertEqual((r.status_code, r.data['status']), (200, 'acknowledged'))
        self.assertEqual(self.client.post(f'/api/cdss/alerts/{alert.pk}/resolve/').status_code, 403)
        self.client.force_authenticate(self.doctor)
        r = self.client.post(f'/api/cdss/alerts/{alert.pk}/resolve/')
        self.assertEqual((r.status_code, r.data['status']), (200, 'resolved'))
        r = self.client.get('/api/cdss/alerts/', {'patient': self.patient.pk})
        self.assertEqual(r.data['count'], 0)  # default list shows active alerts only
        r = self.client.get('/api/cdss/alerts/', {'patient': self.patient.pk, 'status': 'all'})
        self.assertEqual(r.data['count'], 1)

    def test_admin_updates_threshold(self):
        row = CDSSThreshold.objects.get(rule_name='min_remnant_pct')
        url = f'/api/cdss/thresholds/{row.pk}/'
        self.client.force_authenticate(self.doctor)
        self.assertEqual(self.client.patch(url, {'value': '35'}, format='json').status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/cdss/thresholds/').status_code, 200)
        r = self.client.patch(url, {'value': '35'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        row.refresh_from_db()
        self.assertEqual((row.value, row.updated_by), (Decimal('35'), self.admin.staff_profile))
        self.assertEqual(AuditLog.objects.get(entity_type='cdss.cdssthreshold').changes,
                         {'min_remnant_pct': {'from': '30.00', 'to': '35.00'}})
        self.assertEqual(self.client.patch(url, {'value': '-1'}, format='json').status_code, 400)

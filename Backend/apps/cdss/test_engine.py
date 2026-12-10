"""CDSS engine unit tests (spec §13). Pure Python: no database."""
import itertools
from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from .engine import units
from .engine.abo import check_abo_compatibility
from .engine.afp import evaluate_afp
from .engine.donor import evaluate_donor
from .engine.labs import evaluate_abnormal, evaluate_checklist, resolve
from .engine.meld import evaluate_meld, meld_scores
from .engine.milan import evaluate_milan
from .engine.recommendations import for_donor, for_liver
from .engine.registry import default_thresholds, validate_thresholds
from .engine.types import ChecklistEntry, DonorInput, LabValue, LesionInput, MilanInput, VolumetryInput

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
TH = default_thresholds()


def lab(code, value, unit=None, hours_ago=1, **kw):
    unit = units.TARGET_UNITS[code] if unit is None else unit
    return LabValue(code=code, value=value, unit=unit, time=NOW - timedelta(hours=hours_ago), **kw)


def meld_labs(bili=4.0, inr=1.8, cr=1.9, na=130, alb=2.5, **over):
    history = {units.BILI_T: [lab(units.BILI_T, bili)], units.INR: [lab(units.INR, inr)],
               units.CREAT: [lab(units.CREAT, cr)], units.NA: [lab(units.NA, na)], units.ALB: [lab(units.ALB, alb)]}
    history.update(over)
    return {c: resolve(history, c, NOW, 30) for c in (units.BILI_T, units.INR, units.CREAT, units.NA, units.ALB)}


class MeldTests(SimpleTestCase):
    def test_spec_table(self):
        cases = [((4.0, 1.8, 1.9, 130, 2.5, True), (24, 28, 30)),
                 ((0.8, 1.0, 0.7, 140, 4.0, False), (6, 6, 6)),
                 ((30, 6.0, 5.0, 120, 1.0, False), (40, 40, 40))]
        for (bili, inr, cr, na, alb, female), expected in cases:
            s = meld_scores(bili, inr, cr, na, alb, female)
            self.assertEqual((s['meld'], s['meld_na'], s['meld3']), expected, (bili, inr, cr))

    def test_female_flag_changes_meld3_only(self):
        f, m = meld_scores(4.0, 1.8, 1.9, 130, 2.5, True), meld_scores(4.0, 1.8, 1.9, 130, 2.5, False)
        self.assertEqual((f['meld'], f['meld_na']), (m['meld'], m['meld_na']))
        self.assertEqual(round(f['meld3_raw'] - m['meld3_raw'], 2), 1.33)

    def test_dialysis_sets_creatinine_to_maximum(self):
        self.assertEqual(meld_scores(2.0, 1.5, 1.0, dialysis=True)['meld'], meld_scores(2.0, 1.5, 4.0)['meld'])

    def test_evaluate_status_and_alert(self):
        r = evaluate_meld(age=50, female=True, labs=meld_labs(), dialysis=False, alert_value=15)
        self.assertEqual(r.status, 'fail')   # at or above the review value
        self.assertEqual((r.values['meld'], r.values['meld_na'], r.values['meld3']), (24, 28, 30))
        low = evaluate_meld(age=50, female=False, labs=meld_labs(0.8, 1.0, 0.7, 140, 4.0), dialysis=False,
                            alert_value=15)
        self.assertEqual(low.status, 'pass')

    def test_under_18_not_applicable(self):
        r = evaluate_meld(age=17, female=False, labs=meld_labs(), dialysis=False, alert_value=15)
        self.assertEqual(r.status, 'not_applicable')

    def test_missing_lab_is_indeterminate_with_flag(self):
        r = evaluate_meld(age=50, female=False, labs=meld_labs(**{units.INR: []}), dialysis=False, alert_value=15)
        self.assertEqual(r.status, 'indeterminate')
        self.assertIn('INR: no result', r.missing)
        self.assertEqual(r.flags[0].alert_type, 'missing_test')

    def test_stale_lab_counts_as_missing(self):
        r = evaluate_meld(age=50, female=False, dialysis=False, alert_value=15,
                          labs=meld_labs(**{units.CREAT: [lab(units.CREAT, 1.9, hours_ago=31 * 24)]}))
        self.assertEqual(r.status, 'indeterminate')
        self.assertTrue(any('older than 30 days' in m for m in r.missing))

    def test_units(self):
        # INR with an empty unit is accepted
        self.assertEqual(units.normalise(units.INR, 1.8, ''), 1.8)
        # bilirubin and creatinine in µmol/L convert to mg/dL
        self.assertAlmostEqual(units.normalise(units.BILI_T, 68.4, 'µmol/L'), 4.0)
        self.assertAlmostEqual(units.normalise(units.CREAT, 168.0, 'umol/L'), 1.9, places=2)
        self.assertAlmostEqual(units.normalise(units.ALB, 25, 'g/L'), 2.5)
        # an unknown unit gives indeterminate
        self.assertIsNone(units.normalise(units.BILI_T, 4.0, 'mg%'))
        r = evaluate_meld(age=50, female=False, dialysis=False, alert_value=15,
                          labs=meld_labs(**{units.BILI_T: [lab(units.BILI_T, 4.0, unit='mg%')]}))
        self.assertEqual(r.status, 'indeterminate')
        self.assertIn("Total bilirubin: unknown unit 'mg%'", r.missing)

    def test_warnings(self):
        labs = meld_labs(**{units.NA: [lab(units.NA, 130, hours_ago=72)]})
        r = evaluate_meld(age=50, female=False, labs=labs, dialysis=None, alert_value=15)
        self.assertIn('MELD labs were taken more than 48 hours apart.', r.warnings)
        self.assertTrue(any('Dialysis status not recorded' in w for w in r.warnings))


def milan(diameters, invasion='absent', spread='absent', extra=()):
    lesions = [LesionInput(i, i, d, True, 'VI') for i, d in enumerate(diameters, 1)]
    lesions += [LesionInput(100 + i, 100 + i, d, hcc, '') for i, (d, hcc) in enumerate(extra)]
    return evaluate_milan(MilanInput(True, True, invasion, spread, lesions)).values['milan_status']


class MilanTests(SimpleTestCase):
    def test_spec_cases(self):
        self.assertEqual(milan([50]), 'within')
        self.assertEqual(milan([50.1]), 'outside')
        self.assertEqual(milan([30, 30, 30]), 'within')
        self.assertEqual(milan([31, 20]), 'outside')
        self.assertEqual(milan([10, 10, 10, 10]), 'outside')
        self.assertEqual(milan([]), 'not_applicable')
        self.assertEqual(milan([20], invasion='present'), 'outside')
        self.assertEqual(milan([20], spread='indeterminate'), 'indeterminate')

    def test_unclassified_lesions(self):
        self.assertEqual(milan([60], extra=[(15, None)]), 'outside')        # already outside
        self.assertEqual(milan([20], extra=[(15, None)]), 'indeterminate')  # could go either way

    def test_non_hcc_lesions_are_ignored(self):
        self.assertEqual(milan([20], extra=[(80, False)]), 'within')

    def test_missing_diameter_and_unconfirmed_imaging(self):
        r = evaluate_milan(MilanInput(True, True, 'absent', 'absent', [LesionInput(1, 1, None, True)]))
        self.assertEqual(r.values['milan_status'], 'indeterminate')
        r = evaluate_milan(MilanInput(False, True, 'absent', 'absent', []))
        self.assertEqual(r.values['milan_status'], 'indeterminate')
        self.assertIn('confirmed liver lesion analysis', r.missing)

    def test_no_imaging_module(self):
        r = evaluate_milan(None)
        self.assertEqual(r.values['milan_status'], 'indeterminate')
        self.assertEqual(r.flags, [])

    def test_explanation_lists_lesions_and_reason(self):
        r = evaluate_milan(MilanInput(True, True, 'absent', 'absent',
                                      [LesionInput(1, 1, 31, True, 'VII'), LesionInput(2, 2, 20, True, 'II')]))
        text = ' '.join(r.explanation)
        self.assertIn('Lesion 1: 31 mm, segment VII (HCC).', text)
        self.assertIn('one measures 31 mm', text)
        self.assertEqual(r.flags[0].alert_type, 'criteria_not_met')


def donor_input(graft=700, total=1500, remnant=None, recipient_kg=70, **over):
    remnant = total - graft if remnant is None else remnant
    data = dict(donor_age=35, donor_weight_kg=70, donor_height_cm=175, donor_blood_group='O+',
                recipient_blood_group='A+', recipient_weight_kg=recipient_kg,
                volumetry=VolumetryInput(total, graft, remnant), imaging_available=True)
    data.update(over)
    return DonorInput(**data)


def checks(result):
    return {c['code']: c for c in result.values['checks']}


class DonorTests(SimpleTestCase):
    def test_grwr(self):
        r = evaluate_donor(donor_input(graft=700, total=1700), TH)
        self.assertAlmostEqual(r.values['grwr_percent'], 1.0)
        self.assertEqual(r.status, 'pass')
        self.assertEqual(checks(evaluate_donor(donor_input(graft=490, total=1490), TH))['GRWR']['status'],
                         'borderline')
        self.assertAlmostEqual(evaluate_donor(donor_input(graft=490, total=1490), TH).values['grwr_percent'], 0.7)
        fail = evaluate_donor(donor_input(graft=400, total=1400), TH)
        self.assertEqual(checks(fail)['GRWR']['status'], 'fail')
        self.assertEqual(round(fail.values['grwr_percent'], 2), 0.57)

    def test_remnant(self):
        ok = evaluate_donor(donor_input(graft=1000, total=1500, remnant=500), TH)
        self.assertEqual(round(ok.values['remnant_percent'], 1), 33.3)
        self.assertEqual(checks(ok)['REMNANT']['status'], 'pass')
        low = evaluate_donor(donor_input(graft=1080, total=1500, remnant=420), TH)
        self.assertEqual(round(low.values['remnant_percent'], 1), 28.0)
        self.assertEqual(checks(low)['REMNANT']['status'], 'fail')
        self.assertEqual(low.status, 'fail')

    def test_age_limits(self):
        self.assertEqual(checks(evaluate_donor(donor_input(donor_age=55), TH))['AGE']['status'], 'pass')
        self.assertEqual(checks(evaluate_donor(donor_input(donor_age=56), TH))['AGE']['status'], 'fail')
        self.assertEqual(checks(evaluate_donor(donor_input(donor_age=17), TH))['AGE']['status'], 'fail')

    def test_bmi(self):
        self.assertEqual(checks(evaluate_donor(donor_input(donor_weight_kg=100, donor_height_cm=170), TH))
                         ['BMI']['status'], 'fail')

    def test_abo_incompatible_fails(self):
        r = evaluate_donor(donor_input(donor_blood_group='A+', recipient_blood_group='B+'), TH)
        self.assertEqual(r.status, 'fail')
        self.assertIn('ABO', for_donor(r)[0])

    def test_no_volumetry_is_indeterminate(self):
        r = evaluate_donor(donor_input(volumetry=None, imaging_available=False), TH)
        self.assertEqual(r.status, 'indeterminate')
        self.assertIsNone(r.values['grwr_percent'])
        self.assertFalse(any(f.alert_type == 'missing_test' for f in r.flags))  # imaging not built yet
        self.assertEqual(len(r.missing), len(set(r.missing)))   # volumetry listed once, not per check
        # imaging exists but the confirmed split cannot be used: the reason is the missing input, with an alert
        stale = evaluate_donor(donor_input(volumetry=None, imaging_available=True,
                                           volumetry_missing='confirmed volumetry from the last 90 days'), TH)
        self.assertIn('confirmed volumetry from the last 90 days', stale.missing)
        self.assertTrue(any(f.alert_type == 'missing_test' for f in stale.flags))

    def test_invalid_volumes_rejected(self):
        bad = evaluate_donor(donor_input(graft=700, total=1500, remnant=600), TH)   # 1300 vs 1500
        self.assertEqual(checks(bad)['GRWR']['status'], 'indeterminate')
        zero = evaluate_donor(donor_input(graft=0, total=1500, remnant=1500), TH)
        self.assertEqual(zero.status, 'indeterminate')

    def test_fail_beats_missing(self):
        r = evaluate_donor(donor_input(volumetry=None, donor_age=60), TH)
        self.assertEqual(r.status, 'fail')


class AboTests(SimpleTestCase):
    ALLOWED = {('O', 'O'), ('O', 'A'), ('O', 'B'), ('O', 'AB'), ('A', 'A'), ('A', 'AB'),
               ('B', 'B'), ('B', 'AB'), ('AB', 'AB')}

    def test_all_16_pairs(self):
        groups = ['O', 'A', 'B', 'AB']
        for donor, recipient in itertools.product(groups, groups):
            self.assertEqual(check_abo_compatibility(donor + '+', recipient + '+'),
                             (donor, recipient) in self.ALLOWED, (donor, recipient))

    def test_rh_ignored_and_unknown(self):
        self.assertTrue(check_abo_compatibility('A-', 'AB+'))
        self.assertTrue(check_abo_compatibility('O+', 'O-'))
        self.assertIsNone(check_abo_compatibility('', 'A+'))
        self.assertIsNone(check_abo_compatibility('A+', None))


class AfpTests(SimpleTestCase):
    def afp(self, *values, unit='ng/mL'):
        history = [lab(units.AFP, v, unit=unit, hours_ago=1 + i * 24 * 20) for i, v in enumerate(values)]
        return evaluate_afp(history, 10.0, TH, NOW)

    def test_limits(self):
        self.assertEqual(self.afp(1200).flags[0].severity, 'critical')
        self.assertEqual(self.afp(600, 1100).flags[0].severity, 'critical')   # was above 1000, still >= 500
        self.assertEqual(self.afp(450, 1100).flags[0].key, 'AFP_RELATIVE')    # fell below 500
        self.assertEqual(self.afp(450).flags[0].severity, 'warning')
        self.assertEqual(self.afp(8).status, 'pass')

    def test_rising(self):
        rising = self.afp(60, 40)
        self.assertEqual([f.key for f in rising.flags], ['AFP_RISING'])
        self.assertEqual(rising.flags[0].alert_type, 'rising_afp')
        self.assertEqual(self.afp(9, 5).flags, [])   # rose but still normal
        self.assertEqual(self.afp(44, 40).flags, [])  # less than 20 % rise

    def test_missing_and_bad_unit(self):
        self.assertEqual(evaluate_afp([], 10.0, TH, NOW).status, 'indeterminate')
        self.assertEqual(self.afp(20, unit='IU/mL').status, 'indeterminate')

    def test_afp_recommendation(self):
        meld = evaluate_meld(age=50, female=False, labs=meld_labs(), dialysis=False, alert_value=15)
        texts = for_liver(meld, evaluate_milan(None), self.afp(1200))
        self.assertTrue(any('AFP exceeds' in t for t in texts))
        self.assertTrue(any(t.startswith('MELD 28.') for t in texts))


class LabAndChecklistTests(SimpleTestCase):
    def test_abnormal_grouping(self):
        results = [lab(units.ALT, 200, flag='high', order_id=1, result_id=1),
                   lab(units.AST, 150, flag='high', order_id=1, result_id=2),
                   lab(units.NA, 118, flag='critical', order_id=2, result_id=3),
                   lab(units.ALB, 4.0, flag='normal', order_id=2, result_id=4),
                   lab(units.ALT, 90, flag='high', order_id=3, result_id=5, hours_ago=40 * 24)]  # stale
        r = evaluate_abnormal(results, NOW, 30)
        self.assertEqual(sorted((f.key, f.severity) for f in r.flags),
                         [('LAB_CRITICAL:3', 'critical'), ('LAB_ORDER:1', 'warning')])

    def test_checklist(self):
        self.assertEqual(evaluate_checklist(None).status, 'not_applicable')
        self.assertEqual(evaluate_checklist([]).status, 'pass')
        r = evaluate_checklist([ChecklistEntry(7, 3, 'CT liver', 'imaging')])
        self.assertEqual(r.flags[0].key, 'CHECKLIST:7')
        self.assertEqual(r.flags[0].alert_type, 'missing_test')


class ThresholdValidationTests(SimpleTestCase):
    def test_defaults_valid(self):
        self.assertEqual(validate_thresholds(default_thresholds()), {})

    def test_bad_values(self):
        values = default_thresholds() | {'min_grwr_borderline': 0.9, 'min_remnant_pct': 120, 'max_donor_bmi': 0}
        errors = validate_thresholds(values)
        self.assertIn('min_remnant_pct', errors)
        self.assertIn('max_donor_bmi', errors)
        ok_except_order = default_thresholds() | {'min_grwr_borderline': 0.9}
        self.assertIn('min_grwr_borderline', validate_thresholds(ok_except_order))

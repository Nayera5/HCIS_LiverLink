"""
CDSS rules: plain Python, no database. Each function takes numbers and returns numbers or alert dicts,
so it can be tested and explained on its own.

Sources:
- MELD: Kamath P.S. et al., Hepatology 2001; with the UNOS/OPTN rules (lab values below 1.0 count
  as 1.0, creatinine capped at 4.0 and set to 4.0 on dialysis, score capped at 40).
- MELD-Na: Kim W.R. et al., NEJM 2008, as used by OPTN since 2016 (sodium clamped to 125-137,
  applied only when MELD > 11).
- Transplant referral at MELD >= 15: AASLD/AST practice guideline (Martin P. et al., Hepatology 2014).
- AFP > 1000 ng/mL: OPTN policy for liver cancer (HCC) exception points.
"""
import math

MELD_MAX = 40
CREATININE_MAX = 4.0
SODIUM_MIN, SODIUM_MAX = 125.0, 137.0

# Each alert is a dict: {'alert_type', 'severity', 'message'}.


def _alert(alert_type, severity, message):
    return {'alert_type': alert_type, 'severity': severity, 'message': message}


def meld_unrounded(bilirubin, inr, creatinine, on_dialysis=False):
    """MELD before the final rounding, rounded to one decimal (OPTN: 'MELD(i)')."""
    bilirubin = max(float(bilirubin), 1.0)
    inr = max(float(inr), 1.0)
    creatinine = CREATININE_MAX if on_dialysis else min(max(float(creatinine), 1.0), CREATININE_MAX)
    score = 0.957 * math.log(creatinine) + 0.378 * math.log(bilirubin) + 1.120 * math.log(inr) + 0.643
    return round(score * 10, 1)


def meld(bilirubin, inr, creatinine, on_dialysis=False):
    """MELD score (6-40) from bilirubin (mg/dL), INR and creatinine (mg/dL)."""
    return min(round(meld_unrounded(bilirubin, inr, creatinine, on_dialysis)), MELD_MAX)


def meld_na(bilirubin, inr, creatinine, sodium, on_dialysis=False):
    """MELD-Na score (6-40). Sodium (mmol/L) only changes the score when MELD > 11."""
    score = meld_unrounded(bilirubin, inr, creatinine, on_dialysis)
    if score > 11:
        na = min(max(float(sodium), SODIUM_MIN), SODIUM_MAX)
        score = score + 1.32 * (137 - na) - 0.033 * score * (137 - na)
    return min(round(score), MELD_MAX)


def lab_alerts(latest_results):
    """
    One alert per abnormal latest result.
    latest_results: list of dicts {'name', 'value', 'unit', 'flag'} (flag from the lab module).
    """
    alerts = []
    for r in latest_results:
        if r['flag'] not in ('low', 'high', 'critical'):
            continue
        severity = 'critical' if r['flag'] == 'critical' else 'warning'
        alerts.append(_alert('abnormal_lab', severity,
                             f"{r['name']} is {r['flag']}: {r['value']:g} {r['unit']}".strip()))
    return alerts


def afp_alerts(afp_values, rise_limit, critical_level):
    """
    AFP (ng/mL) alerts. afp_values: the patient's AFP results, oldest first.
    - warning when the last result rose by more than `rise_limit` over the one before;
    - critical when the last result is above `critical_level`.
    """
    if not afp_values:
        return []
    last = float(afp_values[-1])
    alerts = []
    if last > critical_level:
        alerts.append(_alert('rising_afp', 'critical',
                             f'AFP is {last:g} ng/mL, above {critical_level:g} ng/mL.'))
    if len(afp_values) >= 2:
        previous = float(afp_values[-2])
        if last - previous > rise_limit:
            alerts.append(_alert('rising_afp', 'warning',
                                 f'AFP rose from {previous:g} to {last:g} ng/mL '
                                 f'(more than {rise_limit:g} ng/mL).'))
    return alerts


def missing_test_alerts(missing_meld_tests, pending_checklist_tests):
    """
    missing_meld_tests: names of MELD inputs with no result (the score cannot be calculated).
    pending_checklist_tests: names of required lab tests still pending in the patient's transplant checklist.
    """
    alerts = []
    if missing_meld_tests:
        alerts.append(_alert('missing_test', 'warning',
                             'MELD cannot be calculated. No result for: ' + ', '.join(missing_meld_tests) + '.'))
    for name in pending_checklist_tests:
        alerts.append(_alert('missing_test', 'info', f'Required test still pending: {name}.'))
    return alerts


def recommendation(meld_score, meld_na_score, referral_level, alerts):
    """The suggestion text shown to the doctor. It summarises; it never decides."""
    lines = []
    label, score = ('MELD-Na', meld_na_score) if meld_na_score is not None else ('MELD', meld_score)
    if score is None:
        lines.append('MELD could not be calculated; order the missing tests.')
    elif score >= referral_level:
        lines.append(f'{label} {score} is at or above {referral_level:g}: '
                     'consider referral for liver transplant evaluation.')
    else:
        lines.append(f'{label} {score} is below {referral_level:g}: continue monitoring.')
    critical = sum(1 for a in alerts if a['severity'] == 'critical')
    if critical:
        lines.append(f'{critical} critical alert{"s" if critical != 1 else ""} need review.')
    return ' '.join(lines)

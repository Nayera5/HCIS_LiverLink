"""MELD, MELD-Na and MELD 3.0 (adults). Formulas are fixed here, not configurable."""
import math
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from . import units
from .labs import missing_input_flag
from .registry import SOURCES
from .types import FAIL, INDETERMINATE, NOT_APPLICABLE, PASS, RuleResult


def round_half_up(x, digits=0):
    """Ordinary rounding (24.5 -> 25). Python's round() would give 24."""
    return float(Decimal(repr(x)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def clamp(x, low, high):
    return max(low, min(high, x))


def meld_scores(bili, inr, cr, na=None, alb=None, female=None, dialysis=False):
    """All scores that the given values allow; a score is None when an input is missing."""
    out = {'meld_i': None, 'meld': None, 'meld_na': None, 'meld3_raw': None, 'meld3': None}

    b, i = max(bili, 1.0), max(inr, 1.0)
    c = 4.0 if dialysis else clamp(cr, 1.0, 4.0)
    meld_i = 10 * (0.957 * math.log(c) + 0.378 * math.log(b) + 1.12 * math.log(i)) + 6.43
    out['meld_i'] = meld_i
    out['meld'] = int(clamp(round_half_up(meld_i), 6, 40))

    if na is not None:
        m = round_half_up(meld_i, 1)
        n = clamp(na, 125, 137)
        meld_na = m + 1.32 * (137 - n) - 0.033 * m * (137 - n) if m > 11 else m
        out['meld_na'] = int(clamp(round_half_up(meld_na), 6, 40))

        if alb is not None and female is not None:
            c3 = 3.0 if dialysis else clamp(cr, 1.0, 3.0)
            a = clamp(alb, 1.5, 3.5)
            lb, lc = math.log(b), math.log(c3)
            meld3 = (1.33 * (1 if female else 0) + 4.56 * lb + 0.82 * (137 - n) - 0.24 * (137 - n) * lb
                     + 9.09 * math.log(i) + 11.14 * lc + 1.85 * (3.5 - a) - 1.83 * (3.5 - a) * lc + 6)
            out['meld3_raw'] = meld3
            out['meld3'] = int(clamp(round_half_up(meld3), 6, 40))
    return out


def evaluate_meld(*, age, female, labs, dialysis, alert_value):
    """
    `labs` maps code -> ResolvedLab (engine.labs.resolve). `dialysis` is True/False, or None when not
    recorded (treated as no dialysis, with a warning). Status: pass = calculated and below the alert
    value; fail = at or above it; indeterminate = an input is missing; not_applicable = under 18.
    """
    result = RuleResult('MELD', INDETERMINATE, source=SOURCES['MELD'])
    if age is None:
        result.missing.append('date of birth')
        return result
    if age < 18:
        result.status = NOT_APPLICABLE
        result.explanation.append(f'Patient is {age}: MELD applies to adults (18 and over).')
        return result

    core = [units.BILI_T, units.INR, units.CREAT, units.NA]
    result.missing = [labs[c].problem for c in core if labs[c].value is None]
    for code in core + [units.ALB]:
        lab = labs[code]
        if lab.value is not None:
            unit = units.TARGET_UNITS[code]
            result.explanation.append(f'{units.LAB_NAMES[code]}: {lab.value:.2f}{" " + unit if unit else ""} '
                                      f'({lab.time:%d %b %Y %H:%M}).')
    if dialysis is None:
        result.warnings.append('Dialysis status not recorded: calculated as no dialysis.')
    elif dialysis:
        result.explanation.append('Dialysis twice in the past 7 days: creatinine set to the maximum.')

    if any(labs[c].value is None for c in core[:3]):
        result.flags.append(missing_input_flag('MELD', result.missing, 'MELD'))
        return result

    times = [labs[c].time for c in core if labs[c].value is not None]
    if max(times) - min(times) > timedelta(hours=48):
        result.warnings.append('MELD labs were taken more than 48 hours apart.')

    na = labs[units.NA].value
    alb = labs[units.ALB].value
    scores = meld_scores(labs[units.BILI_T].value, labs[units.INR].value, labs[units.CREAT].value,
                         na=na, alb=alb, female=female, dialysis=bool(dialysis))
    result.values = {
        **scores, 'alert_value': alert_value, 'dialysis': dialysis,
        'inputs': {units.LAB_NAMES[c]: labs[c].value for c in core + [units.ALB]},
        'result_ids': [labs[c].raw.result_id for c in core + [units.ALB] if labs[c].raw is not None],
    }
    result.explanation.append(f'MELD {scores["meld"]} (unrounded {scores["meld_i"]:.2f}).')
    if scores['meld_na'] is None:
        result.flags.append(missing_input_flag('MELD', result.missing, 'MELD-Na'))
        return result
    result.explanation.append(f'MELD-Na {scores["meld_na"]}.')
    if scores['meld3'] is not None:
        result.explanation.append(f'MELD 3.0 {scores["meld3"]} (shown for information).')
    elif alb is None:
        result.warnings.append('MELD 3.0 not calculated: ' + labs[units.ALB].problem + '.')

    score = scores['meld_na']
    result.values['score'] = score
    result.status = FAIL if score >= alert_value else PASS
    result.explanation.append(
        f'MELD-Na {score} is {"at or above" if score >= alert_value else "below"} the review value {alert_value:g}.')
    return result

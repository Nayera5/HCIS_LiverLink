"""AFP limits and rising-AFP check. AFP is shown next to Milan but never changes milan_status."""
from . import units
from .labs import is_stale
from .registry import SOURCES
from .types import (
    BORDERLINE, CRITERIA_NOT_MET, CRITICAL, FAIL, INDETERMINATE, PASS, RISING_AFP, WARNING, Flag, RuleResult,
)


def evaluate_afp(history, normal_max, th, now):
    """`history`: AFP results (LabValue), newest first. `normal_max`: the catalog's upper normal value."""
    result = RuleResult('AFP', INDETERMINATE, source=SOURCES['AFP'])
    usable = [(lab, units.normalise(units.AFP, lab.value, lab.unit)) for lab in history]
    if not usable:
        result.missing.append('AFP: no result')
        return result
    latest_lab, latest = usable[0]
    if latest is None:
        result.missing.append(f"AFP: unknown unit '{latest_lab.unit}'")
        return result
    if is_stale(latest_lab.time, now, th['lab_max_age_days']):
        result.missing.append(f'AFP: latest result older than {int(th["lab_max_age_days"])} days')
        return result

    earlier = [v for _, v in usable[1:] if v is not None]
    previous = earlier[0] if earlier else None
    highest_earlier = max(earlier) if earlier else None
    absolute, relative = th['afp_absolute_ng_ml'], th['afp_relative_ng_ml']
    after_down, rise = th['afp_after_downstaging_ng_ml'], th['afp_rise_percent']

    result.values = {'latest': latest, 'latest_time': latest_lab.time, 'previous': previous,
                     'highest_earlier': highest_earlier, 'normal_max': normal_max,
                     'result_ids': [lab.result_id for lab, _ in usable[:2]]}
    result.explanation.append(f'Latest AFP {latest:g} ng/mL ({latest_lab.time:%d %b %Y}).')
    result.status = PASS

    critical = None
    if latest > absolute:
        critical = f'AFP {latest:g} ng/mL is above {absolute:g} ng/mL.'
    elif highest_earlier is not None and highest_earlier > absolute and latest >= after_down:
        critical = (f'AFP was {highest_earlier:g} ng/mL earlier and is still {latest:g} ng/mL '
                    f'(must fall below {after_down:g} ng/mL).')
    if critical:
        result.status = FAIL
        result.explanation.append(critical)
        result.flags.append(Flag('AFP_ABSOLUTE', CRITERIA_NOT_MET, CRITICAL, 'AFP_ABSOLUTE', critical,
                                 {'latest': latest}))
    elif latest > relative:
        text = f'AFP {latest:g} ng/mL is above the relative limit of {relative:g} ng/mL.'
        result.status = BORDERLINE
        result.explanation.append(text)
        result.flags.append(Flag('AFP_RELATIVE', CRITERIA_NOT_MET, WARNING, 'AFP_RELATIVE', text, {'latest': latest}))

    if previous is not None and normal_max is not None:
        if latest >= previous * (1 + rise / 100) and latest > normal_max:
            text = (f'AFP is rising: {previous:g} -> {latest:g} ng/mL '
                    f'(at least {rise:g}% higher and above the normal maximum {normal_max:g}).')
            result.explanation.append(text)
            if result.status == PASS:
                result.status = BORDERLINE
            result.flags.append(Flag('AFP_RISING', RISING_AFP, WARNING, 'AFP_RISING', text,
                                     {'previous': previous, 'latest': latest}))
    if result.status == PASS:
        result.explanation.append('Below the configured AFP limits and not rising.')
    return result

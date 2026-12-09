"""Choosing the lab values a rule may use, plus the abnormal-lab and missing-test checks."""
from dataclasses import dataclass
from datetime import timedelta

from . import units
from .types import (
    ABNORMAL_LAB, CRITICAL, FAIL, INDETERMINATE, INFO, MISSING_TEST, NOT_APPLICABLE, PASS, WARNING,
    Flag, RuleResult,
)
from .registry import SOURCES


@dataclass
class ResolvedLab:
    """The newest usable value of one test. `value` is None when it cannot be used (see `problem`)."""

    code: str
    value: float | None
    time: object = None          # datetime of the result used
    raw: object = None           # the LabValue used
    problem: str = ''            # '' or a sentence for the `missing` list


def is_stale(time, now, max_age_days):
    return time < now - timedelta(days=max_age_days)


def resolve(history, code, now, max_age_days):
    """`history` maps code -> list[LabValue], newest first. Use only the newest result."""
    name = units.LAB_NAMES.get(code, code)
    values = history.get(code) or []
    if not values:
        return ResolvedLab(code, None, problem=f'{name}: no result')
    latest = values[0]
    if is_stale(latest.time, now, max_age_days):
        return ResolvedLab(code, None, latest.time, latest,
                           f'{name}: latest result older than {int(max_age_days)} days')
    value = units.normalise(code, latest.value, latest.unit)
    if value is None:
        return ResolvedLab(code, None, latest.time, latest, f"{name}: unknown unit '{latest.unit}'")
    return ResolvedLab(code, value, latest.time, latest)


def evaluate_abnormal(latest_results, now, max_age_days):
    """
    `latest_results`: the newest result of every test (LabValue with flag). Critical -> one critical
    alert per result; high/low -> one warning per lab order.
    """
    flags, explanation, by_order = [], [], {}
    for lab in latest_results:
        if is_stale(lab.time, now, max_age_days) or lab.flag not in ('critical', 'high', 'low'):
            continue
        text = f'{lab.name or lab.code} {lab.value:g} {lab.unit} ({lab.flag})'.replace('  ', ' ')
        explanation.append(text)
        if lab.flag == 'critical':
            flags.append(Flag(f'LAB_CRITICAL:{lab.result_id}', ABNORMAL_LAB, CRITICAL, 'ABNORMAL_LAB',
                              f'Critical lab result: {text}.', {'result_ids': [lab.result_id]}))
        else:
            by_order.setdefault(lab.order_id, []).append((lab, text))
    for order_id, items in sorted(by_order.items(), key=lambda kv: kv[0] or 0):
        flags.append(Flag(
            f'LAB_ORDER:{order_id}', ABNORMAL_LAB, WARNING, 'ABNORMAL_LAB',
            f'Abnormal results in lab order #{order_id}: ' + '; '.join(t for _, t in items) + '.',
            {'order_id': order_id, 'result_ids': [lab.result_id for lab, _ in items]}))
    return RuleResult('ABNORMAL_LAB', FAIL if flags else PASS,
                      values={'count': len(explanation)},
                      explanation=explanation or ['No abnormal results in the last '
                                                  f'{int(max_age_days)} days.'],
                      source=SOURCES['LABS'], flags=flags)


def evaluate_checklist(entries):
    """Required checklist items that are still pending (cases in referral or evaluation)."""
    if entries is None:
        return RuleResult('MISSING_TEST', NOT_APPLICABLE, explanation=['No open transplant work-up.'],
                          source=SOURCES['CHECKLIST'])
    flags = [Flag(f'CHECKLIST:{e.item_id}', MISSING_TEST, INFO, 'MISSING_TEST',
                  f'Required {e.item_type.replace("_", " ")} not completed: {e.item_name} (case #{e.case_id}).',
                  {'checklist_item_id': e.item_id, 'case_id': e.case_id}) for e in entries]
    return RuleResult(
        'MISSING_TEST', INDETERMINATE if entries else PASS,
        values={'pending': len(entries)},
        explanation=[f'Pending: {e.item_name}' for e in entries] or ['All required checklist items are complete.'],
        missing=[e.item_name for e in entries], source=SOURCES['CHECKLIST'], flags=flags)


def missing_input_flag(rule_code, missing, what):
    """One info alert listing absent or stale inputs of a rule."""
    return Flag(f'MISSING_INPUT:{rule_code}', MISSING_TEST, INFO, rule_code,
                f'{what} cannot be assessed. Missing: ' + '; '.join(missing) + '.', {'missing': list(missing)})

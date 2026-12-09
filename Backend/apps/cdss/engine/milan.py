"""
Milan criteria from radiologist-confirmed lesions. Limits are fixed (not configurable) and inclusive:
one HCC up to 50 mm, or 2–3 HCCs each up to 30 mm, with no macrovascular invasion or extrahepatic spread.

RuleResult.status: pass = within, fail = outside; values['milan_status'] holds the model value.
"""
from .registry import SOURCES
from .types import (CRITERIA_NOT_MET, FAIL, INDETERMINATE, INFO, NOT_APPLICABLE, PASS, REVIEW_NEEDED, WARNING, Flag,
                    RuleResult)

SINGLE_MAX_MM = 50.0
MULTIPLE_MAX_MM = 30.0
MAX_LESIONS = 3

_STATUS = {PASS: 'within', FAIL: 'outside', INDETERMINATE: 'indeterminate', NOT_APPLICABLE: 'not_applicable'}


def _finish(result, status, reason=None):
    result.status = status
    result.values['milan_status'] = _STATUS[status]
    if reason:
        result.explanation.append(reason)
    if status == FAIL:
        result.flags.append(Flag('MILAN', CRITERIA_NOT_MET, WARNING, 'MILAN', f'Outside Milan criteria: {reason}',
                                 {'reason': reason}))
    return result


def _describe(lesion):
    size = f'{lesion.diameter_mm:g} mm' if lesion.diameter_mm is not None else 'no confirmed diameter'
    kind = {True: 'HCC', False: 'not HCC', None: 'not classified'}[lesion.counts_as_hcc]
    segment = f', segment {lesion.segment}' if lesion.segment else ''
    return f'Lesion {lesion.number}: {size}{segment} ({kind}).'


def evaluate_milan(inp):
    """`inp` is a MilanInput, or None when the imaging module is not available."""
    result = RuleResult('MILAN', INDETERMINATE, source=SOURCES['MILAN'])
    if inp is None:
        result.missing.append('confirmed imaging (imaging module not available yet)')
        return _finish(result, INDETERMINATE, 'No confirmed imaging data.')

    # 0. AI results the radiologist has not reviewed yet (an alert; never used as values)
    if inp.awaiting_review:
        ids = ', '.join(f'#{i}' for i in inp.awaiting_review)
        result.flags.append(Flag('AI_REVIEW', REVIEW_NEEDED, INFO, 'MILAN',
                                 f'AI liver analysis {ids} is waiting for radiologist review.',
                                 {'analysis_ids': list(inp.awaiting_review)}))

    # 1. Confirmed analysis and signed report, recent enough
    if inp.stale:
        result.missing.append(inp.stale)
    elif not inp.has_confirmed_analysis:
        result.missing.append('confirmed liver lesion analysis')
    if not inp.has_signed_report:
        result.missing.append('signed radiology report')
    if result.missing:
        return _finish(result, INDETERMINATE, 'The confirmed imaging is too old.' if inp.stale
                       else 'Imaging is not confirmed and signed.')

    result.explanation.extend(_describe(lesion) for lesion in inp.lesions)
    hcc = [lesion for lesion in inp.lesions if lesion.counts_as_hcc is True]
    known = [lesion.diameter_mm for lesion in hcc if lesion.diameter_mm is not None]
    result.values.update({'hcc_count': len(hcc), 'diameters_mm': known,
                          'largest_mm': max(known) if known else None,
                          'vascular_invasion': inp.vascular_invasion,
                          'extrahepatic_spread': inp.extrahepatic_spread,
                          'lesion_ids': [lesion.lesion_id for lesion in inp.lesions]})

    # 2. Invasion or spread present
    if inp.vascular_invasion == 'present':
        return _finish(result, FAIL, 'Macrovascular invasion is present.')
    if inp.extrahepatic_spread == 'present':
        return _finish(result, FAIL, 'Extrahepatic spread is present.')

    # 3. Already outside on the confirmed HCC lesions (unclassified lesions can only add to this)
    if len(hcc) > MAX_LESIONS:
        return _finish(result, FAIL, f'{len(hcc)} HCC lesions (more than {MAX_LESIONS}).')
    if any(d > SINGLE_MAX_MM for d in known):
        return _finish(result, FAIL, f'A lesion measures {max(known):g} mm (over {SINGLE_MAX_MM:g} mm).')
    if len(hcc) >= 2 and any(d > MULTIPLE_MAX_MM for d in known):
        return _finish(result, FAIL, f'{len(hcc)} HCC lesions and one measures {max(known):g} mm '
                                     f'(over {MULTIPLE_MAX_MM:g} mm).')

    # 4. Incomplete lesion data
    unclassified = [lesion.number for lesion in inp.lesions if lesion.counts_as_hcc is None]
    no_size = [lesion.number for lesion in hcc if lesion.diameter_mm is None]
    if unclassified:
        result.missing.append('HCC classification of lesion ' + ', '.join(map(str, unclassified)))
    if no_size:
        result.missing.append('confirmed diameter of lesion ' + ', '.join(map(str, no_size)))
    if result.missing:
        return _finish(result, INDETERMINATE, 'Some lesions are not fully reviewed.')

    # 5. No HCC
    if not hcc:
        return _finish(result, NOT_APPLICABLE, 'No lesion counted as HCC.')

    # 6. Invasion / spread not stated
    for field, label in (('vascular_invasion', 'macrovascular invasion'),
                         ('extrahepatic_spread', 'extrahepatic spread')):
        if getattr(inp, field) != 'absent':
            result.missing.append(f'{label} (stated as absent or present in the report)')
    if result.missing:
        return _finish(result, INDETERMINATE, 'Invasion or spread is not stated in the report.')

    # 7. Within
    if len(hcc) == 1:
        reason = f'One HCC lesion of {known[0]:g} mm (up to {SINGLE_MAX_MM:g} mm), no invasion or spread.'
    else:
        reason = (f'{len(hcc)} HCC lesions, largest {max(known):g} mm (each up to {MULTIPLE_MAX_MM:g} mm), '
                  'no invasion or spread.')
    return _finish(result, PASS, reason)

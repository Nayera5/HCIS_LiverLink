"""
Donor suitability for one CaseDonor: GRWR, remnant %, age, BMI and ABO against the configured thresholds.
Unrounded values are compared; rounding is for display only. The UI label is "Meets configured volume
and basic criteria", never "Suitable donor": anatomy, steatosis, psychosocial and medical evaluation
are outside this check.
"""
from .abo import check_abo_compatibility, to_abo
from .labs import missing_input_flag
from .registry import SOURCES
from .types import BORDERLINE, CRITERIA_NOT_MET, FAIL, INDETERMINATE, INFO, PASS, WARNING, Flag, RuleResult

VOLUME_TOLERANCE = 0.02   # graft + remnant may differ from total by at most 2 %

LABELS = {'GRWR': 'GRWR', 'REMNANT': 'Remnant liver', 'AGE': 'Donor age', 'BMI': 'Donor BMI', 'ABO': 'ABO'}


def _check(code, status, text, value=None, missing=None):
    return {'code': code, 'label': LABELS[code], 'status': status, 'value': value, 'text': text,
            'missing': missing or ''}


def _volumetry_problem(v):
    if v.total_ml <= 0 or v.graft_ml <= 0 or v.remnant_ml <= 0:
        return 'volumetry has a zero or negative volume'
    if abs(v.graft_ml + v.remnant_ml - v.total_ml) > VOLUME_TOLERANCE * v.total_ml:
        return 'volumetry graft + remnant differs from total volume by more than 2%'
    return ''


def check_volumes(inp, th):
    """GRWR and remnant checks; both missing until confirmed volumetry exists."""
    v = inp.volumetry
    problem = ''
    if v is None:
        problem = inp.volumetry_missing or ('confirmed volumetry (imaging module not available yet)'
                                            if not inp.imaging_available else 'confirmed volumetry')
    elif _volumetry_problem(v):
        problem = _volumetry_problem(v)
    if problem:
        return [_check('GRWR', INDETERMINATE, 'Cannot calculate GRWR.', missing=problem),
                _check('REMNANT', INDETERMINATE, 'Cannot calculate the remnant.', missing=problem)]

    checks = []
    if inp.recipient_weight_kg:
        graft_g = v.graft_ml * th['graft_density_g_per_ml']
        grwr = graft_g / (inp.recipient_weight_kg * 1000) * 100
        low, floor = th['min_grwr'], th['min_grwr_borderline']
        status = PASS if grwr >= low else BORDERLINE if grwr >= floor else FAIL
        checks.append(_check('GRWR', status, f'GRWR {grwr:.2f}% (graft {v.graft_ml:g} mL ≈ {graft_g:g} g, recipient '
                                             f'{inp.recipient_weight_kg:g} kg; minimum {low:g}%, borderline from '
                                             f'{floor:g}%).', grwr))
    else:
        checks.append(_check('GRWR', INDETERMINATE, 'Cannot calculate GRWR.', missing="recipient's weight"))

    remnant = v.remnant_ml / v.total_ml * 100
    minimum = th['min_remnant_pct']
    checks.append(_check('REMNANT', PASS if remnant >= minimum else FAIL,
                         f'Remnant {remnant:.1f}% ({v.remnant_ml:g} of {v.total_ml:g} mL; minimum {minimum:g}%).',
                         remnant))
    return checks


def check_basics(inp, th):
    checks = []
    low, high = th['min_donor_age'], th['max_donor_age']
    if inp.donor_age is None:
        checks.append(_check('AGE', INDETERMINATE, 'Donor age unknown.', missing="donor's date of birth"))
    else:
        ok = low <= inp.donor_age <= high
        checks.append(_check('AGE', PASS if ok else FAIL,
                             f'Donor age {inp.donor_age} (allowed {low:g}–{high:g}).', inp.donor_age))

    if inp.donor_weight_kg and inp.donor_height_cm:
        bmi = inp.donor_weight_kg / (inp.donor_height_cm / 100) ** 2
        limit = th['max_donor_bmi']
        checks.append(_check('BMI', PASS if bmi <= limit else FAIL, f'Donor BMI {bmi:.1f} (maximum {limit:g}).', bmi))
    else:
        missing = ' and '.join(name for name, value in (("donor's weight", inp.donor_weight_kg),
                                                         ("donor's height", inp.donor_height_cm)) if not value)
        checks.append(_check('BMI', INDETERMINATE, 'Cannot calculate BMI.', missing=missing))

    compatible = check_abo_compatibility(inp.donor_blood_group, inp.recipient_blood_group)
    pair = f'donor {inp.donor_blood_group or "unknown"} -> recipient {inp.recipient_blood_group or "unknown"}'
    if compatible is None:
        missing = ' and '.join(name for name, value in (("donor's blood group", to_abo(inp.donor_blood_group)),
                                                         ("recipient's blood group",
                                                          to_abo(inp.recipient_blood_group))) if not value)
        checks.append(_check('ABO', INDETERMINATE, f'ABO unknown ({pair}).', missing=missing))
    elif compatible:
        checks.append(_check('ABO', PASS, f'ABO compatible ({pair}; Rh ignored).', True))
    else:
        checks.append(_check('ABO', FAIL, f'ABO incompatible ({pair}): standard pathway not suitable, '
                                          'team review needed.', False))
    return checks


def evaluate_donor(inp, th):
    checks = check_volumes(inp, th) + check_basics(inp, th)
    statuses = [c['status'] for c in checks]
    overall = (FAIL if FAIL in statuses else INDETERMINATE if INDETERMINATE in statuses
               else BORDERLINE if BORDERLINE in statuses else PASS)
    by_code = {c['code']: c for c in checks}
    result = RuleResult('DONOR', overall, source=SOURCES['DONOR'],
                        values={'checks': checks, 'grwr_percent': by_code['GRWR']['value'],
                                'remnant_percent': by_code['REMNANT']['value']},
                        explanation=[c['text'] for c in checks],
                        # GRWR and remnant report the same missing volumetry: list it once.
                        missing=list(dict.fromkeys(c['missing'] for c in checks if c['missing'])))

    failed = [c['label'] for c in checks if c['status'] == FAIL]
    if failed:
        result.flags.append(Flag('DONOR', CRITERIA_NOT_MET, WARNING, 'DONOR',
                                 'Donor does not meet: ' + ', '.join(failed) + '.', {'failed': failed}))
    elif overall == BORDERLINE:
        result.flags.append(Flag('DONOR', CRITERIA_NOT_MET, INFO, 'DONOR',
                                 'Borderline GRWR: surgical team review required.', {}))
    # Missing data the team can supply (not the imaging that does not exist yet).
    fixable = [m for m in result.missing if 'not available yet' not in m]
    if fixable:
        result.flags.append(missing_input_flag('DONOR', fixable, 'Donor suitability'))
    return result

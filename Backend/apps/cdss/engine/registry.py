"""Ruleset version, rule sources and threshold defaults (the single list used by seeding and validation)."""

# Change this whenever a rule or formula changes: it is stored with every assessment.
RULESET_VERSION = 'cdss-2026.12-c'   # b: Milan uses confirmed AI imaging; c: donor GRWR/remnant use volumetry

SOURCES = {
    'MELD': 'OPTN MELD/PELD calculator user guide (MELD, MELD-Na, MELD 3.0): '
            'https://optn.transplant.hrsa.gov/media/qmsdjqst/meld-peld-calculator-user-guide.pdf',
    'MILAN': 'AASLD HCC guidance 2023 (https://journals.lww.com/hep/fulltext/10.1097/hep.0000000000000466); '
             'EASL HCC guideline (https://www.journal-of-hepatology.eu/article/S0168-8278(24)02508-X/fulltext)',
    'AFP': 'AASLD HCC guidance 2023; EASL HCC guideline; rise percentage is project configuration',
    'DONOR': 'Graft size (GRWR, remnant): https://aasld.org/liver-fellow-network/core-series/clinical-pearls/'
             'how-much-liver-enough; age and BMI limits are project configuration',
    'ABO': 'ABO compatibility for liver transplant (Rh ignored)',
    'LABS': 'Lab flags from the lab catalog normal and critical ranges',
    'CHECKLIST': 'Transplant case checklist (project configuration)',
    'EVALUATION': 'AASLD/AST adult liver transplant evaluation: https://pmc.ncbi.nlm.nih.gov/articles/PMC13070310/',
}

# rule_name: (default, unit, basis). Editable by super_admin; validated by validate_thresholds().
THRESHOLD_DEFAULTS = {
    'min_grwr': (0.8, '%', 'Commonly used LDLT minimum'),
    'min_grwr_borderline': (0.6, '%', 'Some centres accept 0.6–0.8 in selected recipients'),
    'min_remnant_pct': (30, '%', 'Commonly used; some programmes require 35'),
    'min_donor_age': (18, 'years', 'Legal adult'),
    'max_donor_age': (55, 'years', 'ER diagram default; programme-specific'),
    'max_donor_bmi': (30, 'kg/m²', 'Placeholder; some programmes use stricter limits'),
    'graft_density_g_per_ml': (1.0, 'g/mL', 'Volume-to-weight assumption'),
    'afp_absolute_ng_ml': (1000, 'ng/mL', 'AASLD / EASL HCC transplant guidance'),
    'afp_relative_ng_ml': (400, 'ng/mL', 'Relative limit; verify against the EASL text before sign-off'),
    'afp_after_downstaging_ng_ml': (500, 'ng/mL', 'AASLD, if AFP was ever above 1000'),
    'afp_rise_percent': (20, '%', 'Project placeholder, not a guideline'),
    'lab_max_age_days': (30, 'days', 'Project placeholder'),
    'imaging_max_age_days': (90, 'days', 'Project placeholder'),
    'meld_high_alert': (15, 'points', 'Project default for referral review'),
}

PERCENT_RULES = {'min_grwr', 'min_grwr_borderline', 'min_remnant_pct', 'afp_rise_percent'}


def default_thresholds():
    return {name: float(default) for name, (default, _unit, _basis) in THRESHOLD_DEFAULTS.items()}


def validate_thresholds(values):
    """Return a dict {rule_name: error} for a complete set of threshold values (empty when valid)."""
    errors = {}
    for name, value in values.items():
        if name not in THRESHOLD_DEFAULTS:
            errors[name] = 'Unknown threshold.'
        elif value <= 0:
            errors[name] = 'Must be greater than 0.'
        elif name in PERCENT_RULES and value > 100:
            errors[name] = 'A percentage cannot be above 100.'
    if errors:
        return errors

    def check(lower, upper, message):
        if values[lower] >= values[upper]:
            errors[lower] = message

    check('min_grwr_borderline', 'min_grwr', 'Must be below the minimum GRWR.')
    check('min_donor_age', 'max_donor_age', 'Must be below the maximum donor age.')
    if values['afp_relative_ng_ml'] > values['afp_after_downstaging_ng_ml']:
        errors['afp_relative_ng_ml'] = 'Must not be above the after-downstaging limit.'
    if values['afp_after_downstaging_ng_ml'] > values['afp_absolute_ng_ml']:
        errors['afp_after_downstaging_ng_ml'] = 'Must not be above the absolute limit.'
    for name in ('lab_max_age_days', 'imaging_max_age_days', 'min_donor_age', 'max_donor_age'):
        if values[name] != int(values[name]):
            errors[name] = 'Must be a whole number.'
    return errors

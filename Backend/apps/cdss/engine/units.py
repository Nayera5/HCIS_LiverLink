"""Lab test codes (LOINC, as in seed_lab_tests) and conversion to the units the formulas use."""

BILI_T = '1975-2'
INR = '6301-6'
CREAT = '2160-0'
NA = '2951-2'
ALB = '1751-7'
AFP = '1834-1'
ALT = '1742-6'
AST = '1920-8'

LAB_NAMES = {
    BILI_T: 'Total bilirubin', INR: 'INR', CREAT: 'Creatinine', NA: 'Sodium',
    ALB: 'Albumin', AFP: 'AFP', ALT: 'ALT', AST: 'AST',
}

# Unit each formula expects.
TARGET_UNITS = {
    BILI_T: 'mg/dL', INR: '', CREAT: 'mg/dL', NA: 'mmol/L', ALB: 'g/dL', AFP: 'ng/mL', ALT: 'U/L', AST: 'U/L',
}

_MICRO = ('µmol/l', 'μmol/l', 'umol/l')  # micro sign, Greek mu, plain u
# code -> {unit in lower case: factor that converts to the target unit}
_FACTORS = {
    BILI_T: {'mg/dl': 1.0, **{u: 1 / 17.1 for u in _MICRO}},
    INR: {'': 1.0, 'ratio': 1.0},
    CREAT: {'mg/dl': 1.0, **{u: 1 / 88.4 for u in _MICRO}},
    NA: {'mmol/l': 1.0, 'meq/l': 1.0},
    ALB: {'g/dl': 1.0, 'g/l': 0.1},
    AFP: {'ng/ml': 1.0},
    ALT: {'u/l': 1.0},
    AST: {'u/l': 1.0},
}


def normalise(code, value, unit):
    """The value in the target unit, or None when the unit is not known for this test."""
    factor = _FACTORS.get(code, {}).get((unit or '').strip().lower())
    if factor is None or value is None:
        return None
    return float(value) * factor

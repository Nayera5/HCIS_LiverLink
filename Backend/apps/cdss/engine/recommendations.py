"""Fixed recommendation texts (spec §7). Always phrased as "consider" or "review"; never an order."""
from .types import BORDERLINE, FAIL, INDETERMINATE, PASS

MILAN_WITHIN = 'Within Milan criteria. Consider transplant evaluation if clinically appropriate.'
MILAN_OUTSIDE = 'Outside Milan criteria. Consider tumour board review, including downstaging options.'
MILAN_INVASION = 'Outside criteria due to invasion or spread. Review at multidisciplinary meeting.'
CANNOT_ASSESS = 'Cannot assess {what}. Complete: {missing}.'
AFP_ABSOLUTE = 'AFP exceeds the transplant threshold. Review before any listing decision.'
MELD_HIGH = 'MELD {score}. Consider hepatology review for transplant referral.'
DONOR_PASS = 'Meets configured criteria. Continue full donor evaluation.'
DONOR_BORDERLINE = 'Borderline GRWR. Surgical team review required.'
DONOR_FAIL = 'Does not meet: {criteria}. Review graft type or other donor candidates.'


def for_liver(meld, milan, afp):
    """meld, milan, afp: RuleResult. Returns a list of sentences."""
    texts = []
    if meld.status == FAIL:
        texts.append(MELD_HIGH.format(score=meld.values['score']))
    milan_status = milan.values.get('milan_status')
    if milan_status == 'within':
        texts.append(MILAN_WITHIN)
    elif milan_status == 'outside':
        invaded = 'present' in (milan.values.get('vascular_invasion'), milan.values.get('extrahepatic_spread'))
        texts.append(MILAN_INVASION if invaded else MILAN_OUTSIDE)
    elif milan_status == 'indeterminate':
        texts.append(CANNOT_ASSESS.format(what='Milan criteria', missing='; '.join(milan.missing)))
    if any(flag.key == 'AFP_ABSOLUTE' for flag in afp.flags):
        texts.append(AFP_ABSOLUTE)
    return texts


def for_donor(donor):
    if donor.status == PASS:
        return [DONOR_PASS]
    if donor.status == BORDERLINE:
        return [DONOR_BORDERLINE]
    if donor.status == FAIL:
        failed = [c['label'] for c in donor.values['checks'] if c['status'] == FAIL]
        return [DONOR_FAIL.format(criteria=', '.join(failed))]
    if donor.status == INDETERMINATE:
        return [CANNOT_ASSESS.format(what='donor criteria', missing='; '.join(donor.missing))]
    return []

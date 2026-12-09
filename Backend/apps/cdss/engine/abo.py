"""
ABO compatibility for liver transplant (Rh is ignored). The single ABO table of the project:
apps.transplant imports check_abo_compatibility from here.
"""

# Blood group as stored on Patient (with Rh) -> ABO group.
ABO_GROUP = {
    'A+': 'A', 'A-': 'A',
    'B+': 'B', 'B-': 'B',
    'AB+': 'AB', 'AB-': 'AB',
    'O+': 'O', 'O-': 'O',
}
# Donor ABO -> recipient ABO groups it can give to. O is the universal donor, AB the universal recipient.
ABO_COMPATIBLE_RECIPIENTS = {
    'O': {'O', 'A', 'B', 'AB'},
    'A': {'A', 'AB'},
    'B': {'B', 'AB'},
    'AB': {'AB'},
}


def to_abo(blood_group):
    """'A+' -> 'A'; also accepts a plain ABO group. None when unknown."""
    if blood_group in ABO_COMPATIBLE_RECIPIENTS:
        return blood_group
    return ABO_GROUP.get(blood_group)


def check_abo_compatibility(donor_blood, recipient_blood):
    """Return True/False/None. None when either blood group is unknown."""
    donor, recipient = to_abo(donor_blood), to_abo(recipient_blood)
    if donor is None or recipient is None:
        return None
    return recipient in ABO_COMPATIBLE_RECIPIENTS[donor]

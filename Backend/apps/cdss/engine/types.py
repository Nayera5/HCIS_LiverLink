"""Input and output dataclasses shared by the rule modules."""
from dataclasses import asdict, dataclass, field
from datetime import datetime

# RuleResult.status values
PASS = 'pass'
FAIL = 'fail'
BORDERLINE = 'borderline'
INDETERMINATE = 'indeterminate'
NOT_APPLICABLE = 'not_applicable'

# Alert types and severities (same values as the ClinicalAlert model)
ABNORMAL_LAB = 'abnormal_lab'
RISING_AFP = 'rising_afp'
CRITERIA_NOT_MET = 'criteria_not_met'
MISSING_TEST = 'missing_test'
REVIEW_NEEDED = 'review_needed'
INFO, WARNING, CRITICAL = 'info', 'warning', 'critical'


@dataclass
class Flag:
    """Something that should raise an alert. `key` is unique within one assessment."""

    key: str
    alert_type: str
    severity: str
    rule_code: str
    message: str
    details: dict = field(default_factory=dict)


@dataclass
class RuleResult:
    rule_code: str
    status: str
    values: dict = field(default_factory=dict)        # computed numbers, unrounded
    explanation: list = field(default_factory=list)   # one plain sentence per criterion
    missing: list = field(default_factory=list)       # inputs that were absent or stale
    warnings: list = field(default_factory=list)
    source: str = ''
    flags: list = field(default_factory=list)         # list[Flag]

    def to_dict(self):
        return asdict(self)


@dataclass
class LabValue:
    """One lab result as stored (value in the catalog unit)."""

    code: str
    value: float
    unit: str
    time: datetime
    result_id: int | None = None
    order_id: int | None = None
    flag: str = ''
    name: str = ''


@dataclass
class ChecklistEntry:
    item_id: int
    case_id: int
    item_name: str
    item_type: str


@dataclass
class LesionInput:
    lesion_id: int
    number: int
    diameter_mm: float | None
    counts_as_hcc: bool | None
    segment: str = ''


@dataclass
class MilanInput:
    """Confirmed imaging of a patient: the newest accepted/edited AI analysis and its study's report."""

    has_confirmed_analysis: bool
    has_signed_report: bool
    vascular_invasion: str | None      # present / absent / indeterminate / None
    extrahepatic_spread: str | None
    lesions: list = field(default_factory=list)   # list[LesionInput]
    stale: str = ''                    # set when the confirmed imaging is too old: what is needed instead
    awaiting_review: list = field(default_factory=list)   # [analysis_id] of finished AI runs not reviewed yet


@dataclass
class VolumetryInput:
    total_ml: float
    graft_ml: float
    remnant_ml: float
    graft_type: str = ''


@dataclass
class DonorInput:
    donor_age: int | None
    donor_weight_kg: float | None
    donor_height_cm: float | None
    donor_blood_group: str | None
    recipient_blood_group: str | None
    recipient_weight_kg: float | None
    volumetry: VolumetryInput | None = None
    imaging_available: bool = False     # True since donor volumetry exists (Phase B)
    volumetry_missing: str = ''         # why a confirmed split is not used (e.g. too old); shown as the missing input

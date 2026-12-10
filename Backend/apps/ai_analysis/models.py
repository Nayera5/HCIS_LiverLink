"""
AI image analysis (module 9): one run of the AI service on a CT series, and the lesions it found.

The AI values and the radiologist's confirmed values are kept side by side (spec 4.23, 4.24).
Additions to the spec, needed to run and trace a job:
    AIAnalysis: series_instance_uid, acquisition_number, ai_job_id, error_message, ai_result, seg_file,
                requested_by, created_at, reviewed_at, review_note
    Lesion.review_status: 'pending' until the radiologist reviews the analysis
    Lesion.lirads_category: the radiologist's LI-RADS category of each lesion; LR-5 and LR-TIV count as HCC
                            for the Milan check
    RadiologyReport (spec 4.22): adds vascular_invasion and extrahepatic_spread (the Milan check needs them),
                            created_at and updated_at
VolumetryResult (spec 4.25): a donor's graft / remnant split, confirmed by a radiologist from a reviewed AI analysis.
    It exists only once confirmed. Addition: confirmed_at is set on every confirmation (a new confirmation of the
    same analysis replaces the values; the CDSS keeps the values it used in its snapshot).
"""
from django.db import models
from django.db.models import Q
from django.utils import timezone


LIRADS_CHOICES = [('LR-1', 'LR-1'), ('LR-2', 'LR-2'), ('LR-3', 'LR-3'), ('LR-4', 'LR-4'), ('LR-5', 'LR-5'),
                  ('LR-M', 'LR-M'), ('LR-TIV', 'LR-TIV')]
HCC_LIRADS = ('LR-5', 'LR-TIV')   # categories counted as HCC by the Milan check


def segmentation_path(analysis, filename):
    return f"ai/patient_{analysis.study.patient_id}/{timezone.now():%Y/%m}/analysis_{analysis.pk}_seg.dcm"


class AIAnalysis(models.Model):
    class AnalysisType(models.TextChoices):
        LIVER_LESION = 'liver_lesion', 'Liver and lesions'
        DONOR_VOLUMETRY = 'donor_volumetry', 'Donor volumetry'

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        RUNNING = 'running', 'Running'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'

    class ReviewStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACCEPTED = 'accepted', 'Accepted'
        EDITED = 'edited', 'Edited'
        REJECTED = 'rejected', 'Rejected'

    analysis_id = models.AutoField(primary_key=True)
    study = models.ForeignKey('radiology.DicomStudy', on_delete=models.PROTECT, related_name='ai_analyses',
                              db_column='study_id')
    analysis_type = models.CharField(max_length=20, choices=AnalysisType.choices, default=AnalysisType.LIVER_LESION)
    series_instance_uid = models.CharField(max_length=64, help_text='CT series that was sent to the AI.')
    acquisition_number = models.CharField(max_length=16, blank=True, default='',
                                          help_text='Which scan, when the series holds several (e.g. two phases).')
    model_version = models.CharField(max_length=100, blank=True, default='',
                                     help_text='Filled in from the AI service when the run finishes.')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    ai_job_id = models.CharField(max_length=64, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    ai_result = models.JSONField(null=True, blank=True, help_text='Full answer of the AI service, for tracing.')
    seg_file = models.FileField(upload_to=segmentation_path, max_length=500, blank=True,
                                help_text='DICOM SEG for the viewer: segment 1 = liver, segment n + 1 = lesion n.')
    seg_series_uid = models.CharField(max_length=64, blank=True, default='')
    ai_liver_volume_ml = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    confirmed_liver_volume_ml = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True)
    review_status = models.CharField(max_length=10, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    reviewed_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                    related_name='reviewed_ai_analyses', db_column='reviewed_by')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default='')
    requested_by = models.ForeignKey('accounts.Staff', on_delete=models.PROTECT,
                                     related_name='requested_ai_analyses', db_column='requested_by')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ai_analysis'
        ordering = ['-created_at', '-analysis_id']
        indexes = [models.Index(fields=['study', '-created_at'], name='ai_analysis_study_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=['queued', 'running', 'completed', 'failed']),
                                   name='ai_analysis_status_valid'),
            models.CheckConstraint(condition=Q(review_status__in=['pending', 'accepted', 'edited', 'rejected']),
                                   name='ai_analysis_review_status_valid'),
            # only a finished run can be reviewed
            models.CheckConstraint(condition=Q(review_status='pending') | Q(status='completed'),
                                   name='ai_analysis_review_needs_completed'),
        ]

    def __str__(self):
        return f'AI analysis #{self.pk} ({self.status})'


class Lesion(models.Model):
    class Couinaud(models.TextChoices):
        I = 'I', 'I'
        II = 'II', 'II'
        III = 'III', 'III'
        IV = 'IV', 'IV'
        V = 'V', 'V'
        VI = 'VI', 'VI'
        VII = 'VII', 'VII'
        VIII = 'VIII', 'VIII'

    class ReviewStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACCEPTED = 'accepted', 'Accepted'
        EDITED = 'edited', 'Edited'
        REJECTED = 'rejected', 'Rejected'

    lesion_id = models.AutoField(primary_key=True)
    analysis = models.ForeignKey(AIAnalysis, on_delete=models.CASCADE, related_name='lesions',
                                 db_column='analysis_id')
    lesion_no = models.PositiveIntegerField()
    lirads_category = models.CharField(max_length=6, choices=LIRADS_CHOICES, blank=True, default='',
                                       help_text="Radiologist's LI-RADS category of this lesion.")
    couinaud_segment = models.CharField(max_length=4, choices=Couinaud.choices, blank=True, default='')
    ai_diameter_mm = models.DecimalField(max_digits=6, decimal_places=1)
    ai_volume_ml = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    confirmed_diameter_mm = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True)
    confirmed_volume_ml = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    review_status = models.CharField(max_length=10, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)

    class Meta:
        db_table = 'ai_lesion'
        ordering = ['analysis', 'lesion_no']
        constraints = [
            models.UniqueConstraint(fields=['analysis', 'lesion_no'], name='ai_lesion_no_unique'),
            models.CheckConstraint(condition=Q(ai_diameter_mm__gt=0), name='ai_lesion_diameter_positive'),
            models.CheckConstraint(condition=Q(review_status__in=['pending', 'accepted', 'edited', 'rejected']),
                                   name='ai_lesion_review_status_valid'),
        ]

    def __str__(self):
        return f'Lesion {self.lesion_no} of analysis #{self.analysis_id}'

    @property
    def counts_as_hcc(self):
        """True (LR-5, LR-TIV), False (other categories) or None (not classified yet)."""
        if not self.lirads_category:
            return None
        return self.lirads_category in HCC_LIRADS


class RadiologyReport(models.Model):
    """The radiologist's report of one study (spec 4.22). A signed report cannot be changed."""

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        SIGNED = 'signed', 'Signed'

    class Finding(models.TextChoices):
        ABSENT = 'absent', 'Absent'
        PRESENT = 'present', 'Present'
        INDETERMINATE = 'indeterminate', 'Indeterminate'

    report_id = models.AutoField(primary_key=True)
    study = models.OneToOneField('radiology.DicomStudy', on_delete=models.PROTECT, related_name='report',
                                 db_column='study_id')
    radiologist = models.ForeignKey('accounts.Staff', on_delete=models.PROTECT, related_name='radiology_reports',
                                    db_column='radiologist_id')
    findings = models.TextField(blank=True, default='')
    impression = models.TextField(blank=True, default='')
    lirads_category = models.CharField(max_length=6, choices=LIRADS_CHOICES, blank=True, default='')
    vascular_invasion = models.CharField(max_length=15, choices=Finding.choices, blank=True, default='',
                                         help_text='Macrovascular invasion (Milan check).')
    extrahepatic_spread = models.CharField(max_length=15, choices=Finding.choices, blank=True, default='',
                                           help_text='Extrahepatic spread (Milan check).')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    signed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'radiology_report'
        constraints = [
            models.CheckConstraint(condition=Q(status__in=['draft', 'signed']), name='radiology_report_status_valid'),
            models.CheckConstraint(condition=Q(status='draft') | Q(signed_at__isnull=False),
                                   name='radiology_report_signed_has_time'),
        ]

    def __str__(self):
        return f'Radiology report #{self.pk} ({self.status})'


# Couinaud segments of each graft type. Segment I (caudate) always stays with the donor.
GRAFT_SEGMENTS = {
    'right_lobe': ('V', 'VI', 'VII', 'VIII'),
    'left_lobe': ('II', 'III', 'IV'),
    'left_lateral_segment': ('II', 'III'),
}
VOLUME_TOLERANCE = 0.02   # graft + remnant may differ from the total by at most 2 % (same as the CDSS check)


class VolumetryResult(models.Model):
    """A donor's confirmed graft / remnant split (spec 4.25), used by the CDSS GRWR and remnant checks."""

    class GraftType(models.TextChoices):
        RIGHT_LOBE = 'right_lobe', 'Right lobe (V–VIII)'
        LEFT_LOBE = 'left_lobe', 'Left lobe (II–IV)'
        LEFT_LATERAL_SEGMENT = 'left_lateral_segment', 'Left lateral segment (II–III)'

    volumetry_id = models.AutoField(primary_key=True)
    analysis = models.OneToOneField(AIAnalysis, on_delete=models.PROTECT, related_name='volumetry',
                                    db_column='analysis_id')
    case_donor = models.ForeignKey('transplant.CaseDonor', on_delete=models.PROTECT,
                                   related_name='volumetry_results', db_column='case_donor_id')
    graft_type = models.CharField(max_length=25, choices=GraftType.choices)
    total_volume_ml = models.DecimalField(max_digits=8, decimal_places=1)
    graft_volume_ml = models.DecimalField(max_digits=8, decimal_places=1)
    remnant_volume_ml = models.DecimalField(max_digits=8, decimal_places=1)
    remnant_percent = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    confirmed_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                     related_name='confirmed_volumetry', db_column='confirmed_by')
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ai_volumetry_result'
        constraints = [
            models.CheckConstraint(
                condition=Q(graft_type__in=['right_lobe', 'left_lobe', 'left_lateral_segment']),
                name='ai_volumetry_graft_type_valid'),
            models.CheckConstraint(
                condition=Q(total_volume_ml__gt=0, graft_volume_ml__gt=0, remnant_volume_ml__gt=0),
                name='ai_volumetry_volumes_positive'),
        ]

    def __str__(self):
        return f'Volumetry #{self.pk} of analysis #{self.analysis_id}'

    def save(self, *args, **kwargs):
        self.remnant_percent = round(self.remnant_volume_ml / self.total_volume_ml * 100, 1)
        super().save(*args, **kwargs)

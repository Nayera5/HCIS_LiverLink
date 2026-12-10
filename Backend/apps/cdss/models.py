"""
Module 10 – Clinical Decision Support (ER §4.26–§4.28; LiverLink_CDSS_Implementation_Spec.md).

- CDSSAssessment: one run of the rules for a patient (liver_assessment: MELD, Milan, AFP, labs,
  checklist) or for one donor in a case (donor_suitability), with the suggestion and the doctor's
  decision. Rows are never edited after a decision and never deleted: new data creates a new row.
- ClinicalAlert: an alert raised by an assessment; deduplicated by `dedup_key`.
- CDSSThreshold: admin-editable rule settings (defaults in apps/cdss/engine/registry.py).

Deviations from the ER diagram (recorded in LiverLink.md):
- milan_status adds `indeterminate`; alert_type adds `review_needed` (used from Phase B).
- Additions: case_donor, input_snapshot, results, input_hash, ruleset_version, is_current, trigger,
  decided_at (assessment); rule_code, dedup_key, details, acknowledged_at, resolved_at, updated_at
  (alert). CDSSThreshold.updated_by points to accounts.User and may be empty.
- analysis (→ AIAnalysis): the confirmed AI analysis the Milan check used, if any (Phase B).
"""
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import Q
from django.utils import timezone


class CDSSAssessment(models.Model):

    class AssessmentType(models.TextChoices):
        LIVER = 'liver_assessment', 'Liver assessment'
        DONOR = 'donor_suitability', 'Donor suitability'

    class MilanStatus(models.TextChoices):
        WITHIN = 'within', 'Within'
        OUTSIDE = 'outside', 'Outside'
        NOT_APPLICABLE = 'not_applicable', 'Not applicable'
        INDETERMINATE = 'indeterminate', 'Indeterminate'

    class Decision(models.TextChoices):
        ACCEPTED = 'accepted', 'Accepted'
        OVERRIDDEN = 'overridden', 'Overridden'

    patient = models.ForeignKey('registry.Patient', on_delete=models.PROTECT, related_name='cdss_assessments',
                                help_text='Patient assessed (the donor for donor_suitability).')
    case = models.ForeignKey('transplant.TransplantCase', null=True, blank=True, on_delete=models.PROTECT,
                             related_name='cdss_assessments')
    case_donor = models.ForeignKey('transplant.CaseDonor', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='cdss_assessments')
    analysis = models.ForeignKey('ai_analysis.AIAnalysis', null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='cdss_assessments',
                                 help_text='Confirmed AI analysis used by the Milan check (imaging-based input).')
    assessment_type = models.CharField(max_length=20, choices=AssessmentType.choices)
    meld_score = models.PositiveSmallIntegerField(null=True, blank=True)
    meld_na_score = models.PositiveSmallIntegerField(null=True, blank=True)
    milan_status = models.CharField(max_length=15, choices=MilanStatus.choices, blank=True, default='')
    grwr_percent = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    remnant_percent = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    recommendation = models.TextField(blank=True)
    decision = models.CharField(max_length=10, choices=Decision.choices, null=True, blank=True,
                                help_text='Empty while pending.')
    decision_reason = models.TextField(blank=True)
    decided_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='cdss_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    input_snapshot = models.JSONField(encoder=DjangoJSONEncoder, help_text='Inputs the rules used.')
    results = models.JSONField(encoder=DjangoJSONEncoder, help_text='Every rule result with its explanation.')
    input_hash = models.CharField(max_length=64)
    ruleset_version = models.CharField(max_length=30)
    is_current = models.BooleanField(default=True)
    trigger = models.CharField(max_length=40, blank=True, help_text='What caused this run.')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['patient', 'assessment_type', '-created_at'], name='cdss_assess_patient_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(assessment_type__in=['liver_assessment', 'donor_suitability']),
                                   name='cdss_assessment_type_valid'),
            models.CheckConstraint(
                condition=Q(milan_status__in=['', 'within', 'outside', 'not_applicable', 'indeterminate']),
                name='cdss_assessment_milan_valid'),
            models.CheckConstraint(condition=Q(decision__isnull=True) | Q(decision__in=['accepted', 'overridden']),
                                   name='cdss_assessment_decision_valid'),
            models.CheckConstraint(condition=~Q(decision='overridden') | ~Q(decision_reason=''),
                                   name='cdss_assessment_override_reason'),
            models.CheckConstraint(
                condition=Q(assessment_type='liver_assessment', case_donor__isnull=True)
                | Q(assessment_type='donor_suitability', case_donor__isnull=False),
                name='cdss_assessment_donor_link'),
            # One current assessment per patient (liver) and per case donor (donor suitability).
            models.UniqueConstraint(fields=['patient', 'assessment_type'],
                                    condition=Q(is_current=True, case_donor__isnull=True),
                                    name='cdss_one_current_liver'),
            models.UniqueConstraint(fields=['case_donor'], condition=Q(is_current=True),
                                    name='cdss_one_current_donor'),
        ]

    def __str__(self):
        return f'{self.get_assessment_type_display()} #{self.pk} (patient {self.patient_id})'

    def save(self, *args, **kwargs):
        # A decided assessment is never edited; only the is_current switch may change.
        if not self._state.adding and set(kwargs.get('update_fields') or []) != {'is_current'}:
            if type(self).objects.filter(pk=self.pk, decision__isnull=False).exists():
                raise PermissionError('A decided assessment cannot be changed.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError('Assessments are never deleted.')


class ClinicalAlert(models.Model):

    class AlertType(models.TextChoices):
        ABNORMAL_LAB = 'abnormal_lab', 'Abnormal lab'
        RISING_AFP = 'rising_afp', 'Rising AFP'
        CRITERIA_NOT_MET = 'criteria_not_met', 'Criteria not met'
        MISSING_TEST = 'missing_test', 'Missing test'
        REVIEW_NEEDED = 'review_needed', 'Review needed'

    class Severity(models.TextChoices):
        INFO = 'info', 'Info'
        WARNING = 'warning', 'Warning'
        CRITICAL = 'critical', 'Critical'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        ACKNOWLEDGED = 'acknowledged', 'Acknowledged'
        RESOLVED = 'resolved', 'Resolved'

    SEVERITY_RANK = {'info': 0, 'warning': 1, 'critical': 2}

    patient = models.ForeignKey('registry.Patient', on_delete=models.PROTECT, related_name='clinical_alerts')
    assessment = models.ForeignKey(CDSSAssessment, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='alerts', help_text='Latest assessment that raised it.')
    alert_type = models.CharField(max_length=20, choices=AlertType.choices)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    message = models.TextField()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.OPEN)
    acknowledged_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='acknowledged_alerts')
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    rule_code = models.CharField(max_length=30)
    dedup_key = models.CharField(max_length=150, help_text='Same key = same alert (patient + rule + scope).')
    details = models.JSONField(encoder=DjangoJSONEncoder, default=dict, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['status', 'severity'], name='cdss_alert_status_idx'),
                   models.Index(fields=['patient', 'status'], name='cdss_alert_patient_idx')]
        constraints = [
            models.CheckConstraint(
                condition=Q(alert_type__in=['abnormal_lab', 'rising_afp', 'criteria_not_met', 'missing_test',
                                            'review_needed']),
                name='cdss_alert_type_valid'),
            models.CheckConstraint(condition=Q(severity__in=['info', 'warning', 'critical']),
                                   name='cdss_alert_severity_valid'),
            models.CheckConstraint(condition=Q(status__in=['open', 'acknowledged', 'resolved']),
                                   name='cdss_alert_status_valid'),
            models.UniqueConstraint(fields=['dedup_key'], condition=~Q(status='resolved'),
                                    name='cdss_alert_one_active_per_key'),
        ]

    def __str__(self):
        return f'{self.get_severity_display()} {self.get_alert_type_display()} #{self.pk} ({self.status})'

    @property
    def needs_attention(self):
        """Open, or critical and never acknowledged (critical alerts stay visible until acknowledged)."""
        return self.status == self.Status.OPEN or (
            self.severity == self.Severity.CRITICAL and self.acknowledged_at is None)

    @classmethod
    def attention_q(cls):
        return Q(status=cls.Status.OPEN) | Q(severity=cls.Severity.CRITICAL, acknowledged_at__isnull=True)


class CDSSThreshold(models.Model):
    rule_name = models.CharField(max_length=50, unique=True)
    value = models.DecimalField(max_digits=10, decimal_places=3)
    unit = models.CharField(max_length=20, blank=True)
    updated_by = models.ForeignKey('accounts.User', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='cdss_threshold_changes',
                                   help_text='Empty for seeded values.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['rule_name']
        verbose_name = 'CDSS threshold'

    def __str__(self):
        return f'{self.rule_name} = {self.value} {self.unit}'.strip()

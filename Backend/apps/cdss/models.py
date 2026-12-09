"""Clinical Decision Support models (spec 4.26-4.28): thresholds, assessments and alerts.

The CDSS only suggests; the doctor decides (accepts or overrides with a reason).
"""
from django.db import models
from django.db.models import Q
from django.utils import timezone


class CDSSThreshold(models.Model):
    """One admin-editable rule value, e.g. min_grwr = 0.8 % (4.28)."""

    rule_name = models.CharField(max_length=50, unique=True)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=20, blank=True)
    # Spec says required; empty only for the default values seeded by the migration.
    updated_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='cdss_thresholds')
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['rule_name']

    def __str__(self):
        return f'{self.rule_name} = {self.value} {self.unit}'.strip()


class CDSSAssessment(models.Model):
    """One run of the decision-support rules for a patient (4.26)."""

    class AssessmentType(models.TextChoices):
        LIVER_ASSESSMENT = 'liver_assessment', 'Liver assessment'
        DONOR_SUITABILITY = 'donor_suitability', 'Donor suitability'

    class MilanStatus(models.TextChoices):
        WITHIN = 'within', 'Within'
        OUTSIDE = 'outside', 'Outside'
        NOT_APPLICABLE = 'not_applicable', 'Not applicable'

    class Decision(models.TextChoices):
        ACCEPTED = 'accepted', 'Accepted'
        OVERRIDDEN = 'overridden', 'Overridden'

    patient = models.ForeignKey('registry.Patient', on_delete=models.PROTECT, related_name='cdss_assessments')
    # The `analysis` link to AIAnalysis is added together with module 9 (AI image analysis).
    case = models.ForeignKey('transplant.TransplantCase', null=True, blank=True, on_delete=models.PROTECT,
                             related_name='cdss_assessments')
    assessment_type = models.CharField(max_length=20, choices=AssessmentType.choices)
    meld_score = models.IntegerField(null=True, blank=True)
    meld_na_score = models.IntegerField(null=True, blank=True)
    milan_status = models.CharField(max_length=15, choices=MilanStatus.choices, blank=True)
    grwr_percent = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    remnant_percent = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    recommendation = models.TextField(blank=True)
    # Additions to the spec: the lab values used (for traceability) and the dialysis answer.
    on_dialysis = models.BooleanField(default=False, help_text='Dialysis at least twice in the past week.')
    inputs = models.JSONField(default=dict, blank=True, help_text='Lab values and dates the rules used.')
    decision = models.CharField(max_length=10, choices=Decision.choices, blank=True)
    decision_reason = models.TextField(blank=True)
    decided_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='cdss_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    run_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                               related_name='cdss_runs')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['patient', '-created_at'], name='cdss_assess_patient_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(assessment_type__in=['liver_assessment', 'donor_suitability']),
                                   name='cdss_assessment_type_valid'),
            models.CheckConstraint(condition=Q(decision__in=['', 'accepted', 'overridden']),
                                   name='cdss_assessment_decision_valid'),
            # Business rule: a reason is required when the doctor overrides the suggestion.
            models.CheckConstraint(condition=~Q(decision='overridden') | ~Q(decision_reason=''),
                                   name='cdss_assessment_override_has_reason'),
        ]

    def __str__(self):
        return f'CDSSAssessment #{self.pk} ({self.assessment_type})'


class ClinicalAlert(models.Model):
    """An alert for the care team: abnormal lab, rising AFP, criteria not met, missing test (4.27)."""

    class AlertType(models.TextChoices):
        ABNORMAL_LAB = 'abnormal_lab', 'Abnormal lab'
        RISING_AFP = 'rising_afp', 'Rising AFP'
        CRITERIA_NOT_MET = 'criteria_not_met', 'Criteria not met'
        MISSING_TEST = 'missing_test', 'Missing test'

    class Severity(models.TextChoices):
        INFO = 'info', 'Info'
        WARNING = 'warning', 'Warning'
        CRITICAL = 'critical', 'Critical'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        ACKNOWLEDGED = 'acknowledged', 'Acknowledged'
        RESOLVED = 'resolved', 'Resolved'

    patient = models.ForeignKey('registry.Patient', on_delete=models.PROTECT, related_name='clinical_alerts')
    assessment = models.ForeignKey(CDSSAssessment, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='alerts')
    alert_type = models.CharField(max_length=20, choices=AlertType.choices)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    message = models.TextField()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.OPEN)
    acknowledged_by = models.ForeignKey('accounts.Staff', null=True, blank=True, on_delete=models.PROTECT,
                                        related_name='acknowledged_alerts')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['patient', 'status'], name='cdss_alert_patient_idx')]
        constraints = [
            models.CheckConstraint(
                condition=Q(alert_type__in=['abnormal_lab', 'rising_afp', 'criteria_not_met', 'missing_test']),
                name='cdss_alert_type_valid'),
            models.CheckConstraint(condition=Q(severity__in=['info', 'warning', 'critical']),
                                   name='cdss_alert_severity_valid'),
            models.CheckConstraint(condition=Q(status__in=['open', 'acknowledged', 'resolved']),
                                   name='cdss_alert_status_valid'),
        ]

    def __str__(self):
        return f'{self.alert_type} ({self.severity}, {self.status})'

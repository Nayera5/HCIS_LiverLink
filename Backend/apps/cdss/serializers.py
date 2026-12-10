"""CDSS API serializers."""
from rest_framework import serializers

from .models import CDSSAssessment, ClinicalAlert


def staff_name(staff):
    return (staff.user.get_full_name() or staff.user.username) if staff else None


class AssessmentSerializer(serializers.ModelSerializer):
    """List view: scores, statuses and the decision; no inputs."""

    decided_by_name = serializers.SerializerMethodField()
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    statuses = serializers.SerializerMethodField()
    overall_status = serializers.SerializerMethodField()

    class Meta:
        model = CDSSAssessment
        fields = ['id', 'assessment_type', 'patient', 'patient_mrn', 'patient_name', 'case', 'case_donor', 'analysis',
                  'meld_score', 'meld_na_score', 'milan_status', 'grwr_percent', 'remnant_percent',
                  'recommendation', 'decision', 'decision_reason', 'decided_by', 'decided_by_name', 'decided_at',
                  'is_current', 'trigger', 'ruleset_version', 'created_at', 'statuses', 'overall_status']
        read_only_fields = fields

    def get_decided_by_name(self, obj):
        return staff_name(obj.decided_by)

    def get_statuses(self, obj):
        """rule code -> status, for badges without loading the full results."""
        return {code: result.get('status') for code, result in (obj.results or {}).items()}

    def get_overall_status(self, obj):
        if obj.assessment_type == CDSSAssessment.AssessmentType.DONOR:
            return (obj.results or {}).get('DONOR', {}).get('status')
        return None


class AssessmentDetailSerializer(AssessmentSerializer):
    """Detail view: everything needed to trace the result (inputs, thresholds, explanations, sources)."""

    class Meta(AssessmentSerializer.Meta):
        fields = AssessmentSerializer.Meta.fields + ['input_snapshot', 'results', 'input_hash']
        read_only_fields = fields


class DecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=CDSSAssessment.Decision.choices)
    decision_reason = serializers.CharField(required=False, allow_blank=True, max_length=2000, trim_whitespace=True)

    def validate(self, data):
        if data['decision'] == CDSSAssessment.Decision.OVERRIDDEN and not data.get('decision_reason'):
            raise serializers.ValidationError({'decision_reason': 'A reason is required to override the suggestion.'})
        return data


class RunSerializer(serializers.Serializer):
    dialysis_twice_past_week = serializers.BooleanField(required=False, allow_null=True, default=None)


class AlertSerializer(serializers.ModelSerializer):
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    acknowledged_by_name = serializers.SerializerMethodField()
    needs_attention = serializers.BooleanField(read_only=True)

    class Meta:
        model = ClinicalAlert
        fields = ['id', 'patient', 'patient_mrn', 'patient_name', 'assessment', 'alert_type', 'severity', 'message',
                  'status', 'rule_code', 'details', 'acknowledged_by', 'acknowledged_by_name', 'acknowledged_at',
                  'resolved_at', 'created_at', 'updated_at', 'needs_attention']
        read_only_fields = fields

    def get_acknowledged_by_name(self, obj):
        return staff_name(obj.acknowledged_by)


class ThresholdUpdateSerializer(serializers.Serializer):
    values = serializers.DictField(child=serializers.DecimalField(max_digits=10, decimal_places=3))

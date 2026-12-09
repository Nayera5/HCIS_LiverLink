from rest_framework import serializers

from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert


def _staff_name(staff):
    return staff.user.get_full_name() if staff is not None else None


class CDSSThresholdSerializer(serializers.ModelSerializer):
    updated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CDSSThreshold
        fields = ['id', 'rule_name', 'value', 'unit', 'updated_by', 'updated_by_name', 'updated_at']
        read_only_fields = ['rule_name', 'unit', 'updated_by', 'updated_at']

    def get_updated_by_name(self, obj):
        return _staff_name(obj.updated_by)

    def validate_value(self, value):
        if value < 0:
            raise serializers.ValidationError('The value cannot be negative.')
        return value


class ClinicalAlertSerializer(serializers.ModelSerializer):
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    acknowledged_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ClinicalAlert
        fields = ['id', 'patient', 'patient_mrn', 'patient_name', 'assessment', 'alert_type', 'severity',
                  'message', 'status', 'acknowledged_by', 'acknowledged_by_name', 'created_at']
        read_only_fields = fields

    def get_acknowledged_by_name(self, obj):
        return _staff_name(obj.acknowledged_by)


class CDSSAssessmentSerializer(serializers.ModelSerializer):
    alerts = ClinicalAlertSerializer(many=True, read_only=True)
    run_by_name = serializers.SerializerMethodField()
    decided_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CDSSAssessment
        fields = ['id', 'patient', 'case', 'assessment_type', 'meld_score', 'meld_na_score', 'milan_status',
                  'grwr_percent', 'remnant_percent', 'recommendation', 'on_dialysis', 'inputs',
                  'decision', 'decision_reason', 'decided_by', 'decided_by_name', 'decided_at',
                  'run_by', 'run_by_name', 'created_at', 'alerts']
        read_only_fields = fields

    def get_run_by_name(self, obj):
        return _staff_name(obj.run_by)

    def get_decided_by_name(self, obj):
        return _staff_name(obj.decided_by)


class RunAssessmentSerializer(serializers.Serializer):
    on_dialysis = serializers.BooleanField(default=False)


class DecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=CDSSAssessment.Decision.choices)
    decision_reason = serializers.CharField(required=False, allow_blank=True, default='')

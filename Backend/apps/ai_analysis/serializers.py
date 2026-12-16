from decimal import Decimal

from rest_framework import serializers

from .models import LIRADS_CHOICES, AIAnalysis, Lesion, RadiologyReport, VolumetryResult


class LesionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Lesion
        fields = ['lesion_id', 'lesion_no', 'couinaud_segment', 'ai_diameter_mm', 'ai_volume_ml',
                  'confirmed_diameter_mm', 'confirmed_volume_ml', 'review_status', 'lirads_category',
                  'counts_as_hcc']


class AIAnalysisSerializer(serializers.ModelSerializer):
    lesions = LesionSerializer(many=True, read_only=True)
    patient = serializers.IntegerField(source='study.patient_id', read_only=True)
    requested_by_name = serializers.CharField(source='requested_by.user.get_full_name', read_only=True)
    reviewed_by_name = serializers.SerializerMethodField()
    segmentation_url = serializers.SerializerMethodField()
    warnings = serializers.SerializerMethodField()
    segment_volumes_ml = serializers.SerializerMethodField()
    segment_masks = serializers.SerializerMethodField()

    class Meta:
        model = AIAnalysis
        fields = ['analysis_id', 'study', 'patient', 'analysis_type', 'series_instance_uid', 'acquisition_number',
                  'model_version', 'status', 'error_message', 'ai_liver_volume_ml', 'confirmed_liver_volume_ml',
                  'review_status', 'reviewed_by', 'reviewed_by_name', 'reviewed_at', 'review_note',
                  'requested_by', 'requested_by_name', 'created_at', 'started_at', 'finished_at',
                  'seg_series_uid', 'segmentation_url', 'warnings', 'segment_volumes_ml', 'segment_masks', 'lesions']

    def get_reviewed_by_name(self, obj):
        return obj.reviewed_by.user.get_full_name() if obj.reviewed_by else ''

    def get_segmentation_url(self, obj):
        return f'/api/ai/analyses/{obj.pk}/segmentation/' if obj.seg_file else ''

    def get_warnings(self, obj):
        return (obj.ai_result or {}).get('warnings', [])

    def get_segment_volumes_ml(self, obj):
        """AI volume of each Couinaud segment, e.g. {'I': 61.2, ...}; empty when the segments step did not run."""
        return (obj.ai_result or {}).get('segment_volumes_ml') or {}

    def get_segment_masks(self, obj):
        """State of a request to add the segment masks to an older run (see services.request_segment_masks), or null."""
        return (obj.ai_result or {}).get('segment_masks_update')


class RunSerializer(serializers.Serializer):
    series_instance_uid = serializers.CharField(max_length=64)
    acquisition_number = serializers.CharField(max_length=16, required=False, allow_blank=True, default='')


class LesionReviewSerializer(serializers.Serializer):
    lesion_id = serializers.IntegerField()
    review_status = serializers.ChoiceField(choices=['edited', 'rejected'])
    confirmed_diameter_mm = serializers.DecimalField(max_digits=6, decimal_places=1, min_value=Decimal('0.1'),
                                                     required=False, allow_null=True)
    confirmed_volume_ml = serializers.DecimalField(max_digits=8, decimal_places=2, min_value=0,
                                                   required=False, allow_null=True)

    def validate(self, data):
        if data['review_status'] == 'edited' and data.get('confirmed_diameter_mm') is None:
            raise serializers.ValidationError('An edited lesion needs confirmed_diameter_mm.')
        return data


class ClassificationSerializer(serializers.Serializer):
    lesion_id = serializers.IntegerField()
    lirads_category = serializers.ChoiceField(choices=LIRADS_CHOICES, allow_blank=True)


class ReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=['accepted', 'edited', 'rejected'])
    confirmed_liver_volume_ml = serializers.DecimalField(max_digits=8, decimal_places=1, min_value=0,
                                                         required=False, allow_null=True)
    lesions = LesionReviewSerializer(many=True, required=False, default=list)
    classifications = ClassificationSerializer(many=True, required=False, default=list)
    note = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, data):
        if data['decision'] == 'rejected' and not data['note'].strip():
            raise serializers.ValidationError({'note': 'Give the reason for rejecting the AI result.'})
        for name in ('lesions', 'classifications'):
            ids = [item['lesion_id'] for item in data[name]]
            if len(ids) != len(set(ids)):
                raise serializers.ValidationError({name: 'A lesion is listed twice.'})
        return data


class VolumetrySerializer(serializers.ModelSerializer):
    confirmed_by_name = serializers.SerializerMethodField()
    case = serializers.IntegerField(source='case_donor.case_id', read_only=True)

    class Meta:
        model = VolumetryResult
        fields = ['volumetry_id', 'analysis', 'case_donor', 'case', 'graft_type', 'total_volume_ml',
                  'graft_volume_ml', 'remnant_volume_ml', 'remnant_percent', 'confirmed_by', 'confirmed_by_name',
                  'confirmed_at']

    def get_confirmed_by_name(self, obj):
        return obj.confirmed_by.user.get_full_name() if obj.confirmed_by else ''


class VolumetryConfirmSerializer(serializers.Serializer):
    graft_type = serializers.ChoiceField(choices=VolumetryResult.GraftType.choices)
    graft_volume_ml = serializers.DecimalField(max_digits=8, decimal_places=1, min_value=Decimal('0.1'))
    remnant_volume_ml = serializers.DecimalField(max_digits=8, decimal_places=1, min_value=Decimal('0.1'))
    case_donor = serializers.IntegerField(required=False, allow_null=True, default=None)


class RadiologyReportSerializer(serializers.ModelSerializer):
    radiologist_name = serializers.CharField(source='radiologist.user.get_full_name', read_only=True)

    class Meta:
        model = RadiologyReport
        fields = ['report_id', 'study', 'radiologist', 'radiologist_name', 'findings', 'impression',
                  'lirads_category', 'vascular_invasion', 'extrahepatic_spread', 'status', 'signed_at',
                  'created_at', 'updated_at']
        read_only_fields = ['report_id', 'study', 'radiologist', 'status', 'signed_at', 'created_at', 'updated_at']

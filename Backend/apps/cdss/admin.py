"""Read-only admin views of CDSS data. Thresholds are edited through the API (validated and audited)."""
from django.contrib import admin

from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CDSSAssessment)
class CDSSAssessmentAdmin(ReadOnlyAdmin):
    list_display = ('id', 'assessment_type', 'patient', 'meld_na_score', 'milan_status', 'decision', 'is_current',
                    'created_at')
    list_filter = ('assessment_type', 'is_current', 'decision')


@admin.register(ClinicalAlert)
class ClinicalAlertAdmin(ReadOnlyAdmin):
    list_display = ('id', 'patient', 'alert_type', 'severity', 'status', 'created_at')
    list_filter = ('status', 'severity', 'alert_type')


@admin.register(CDSSThreshold)
class CDSSThresholdAdmin(ReadOnlyAdmin):
    list_display = ('rule_name', 'value', 'unit', 'updated_by', 'updated_at')

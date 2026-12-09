from django.contrib import admin

from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert


@admin.register(CDSSThreshold)
class CDSSThresholdAdmin(admin.ModelAdmin):
    list_display = ['rule_name', 'value', 'unit', 'updated_by', 'updated_at']


@admin.register(CDSSAssessment)
class CDSSAssessmentAdmin(admin.ModelAdmin):
    list_display = ['id', 'patient', 'assessment_type', 'meld_score', 'meld_na_score', 'decision', 'created_at']
    list_filter = ['assessment_type', 'decision']


@admin.register(ClinicalAlert)
class ClinicalAlertAdmin(admin.ModelAdmin):
    list_display = ['id', 'patient', 'alert_type', 'severity', 'status', 'created_at']
    list_filter = ['alert_type', 'severity', 'status']

from django.contrib import admin

from .models import AIAnalysis, Lesion, RadiologyReport


class LesionInline(admin.TabularInline):
    model = Lesion
    extra = 0


@admin.register(AIAnalysis)
class AIAnalysisAdmin(admin.ModelAdmin):
    list_display = ('analysis_id', 'study', 'status', 'review_status', 'ai_liver_volume_ml', 'created_at')
    list_filter = ('status', 'review_status')
    inlines = [LesionInline]


@admin.register(RadiologyReport)
class RadiologyReportAdmin(admin.ModelAdmin):
    list_display = ('report_id', 'study', 'radiologist', 'status', 'lirads_category', 'signed_at')
    list_filter = ('status', 'lirads_category')

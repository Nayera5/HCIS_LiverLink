"""Clinical decision support API (module 10), mounted at /api/cdss/."""
from django.urls import path

from . import views

urlpatterns = [
    path('patients/<int:pk>/summary/', views.PatientSummaryView.as_view(), name='cdss_patient_summary'),
    path('patients/<int:pk>/assessments/', views.PatientAssessmentsView.as_view(), name='cdss_patient_assessments'),
    path('patients/<int:pk>/assessments/run/', views.RunAssessmentView.as_view(), name='cdss_run'),
    path('assessments/<int:pk>/', views.AssessmentDetailView.as_view(), name='cdss_assessment_detail'),
    path('assessments/<int:pk>/decision/', views.DecisionView.as_view(), name='cdss_decision'),
    path('cases/<int:pk>/donor-comparison/', views.DonorComparisonView.as_view(), name='cdss_donor_comparison'),
    path('alerts/', views.AlertListView.as_view(), name='cdss_alerts'),
    path('alerts/count/', views.AlertCountView.as_view(), name='cdss_alert_count'),
    path('alerts/<int:pk>/acknowledge/', views.AcknowledgeAlertView.as_view(), name='cdss_acknowledge'),
    path('thresholds/', views.ThresholdsView.as_view(), name='cdss_thresholds'),
    path('thresholds/history/', views.ThresholdHistoryView.as_view(), name='cdss_threshold_history'),
]

from django.urls import path

from . import views

# Mounted under /api/cdss/ in config/urls.py.
urlpatterns = [
    path('patients/<int:patient_id>/assessments/', views.PatientAssessmentsView.as_view(),
         name='cdss_patient_assessments'),
    path('assessments/<int:pk>/', views.AssessmentDetailView.as_view(), name='cdss_assessment_detail'),
    path('assessments/<int:pk>/decide/', views.AssessmentDecisionView.as_view(), name='cdss_assessment_decide'),
    path('alerts/', views.AlertListView.as_view(), name='cdss_alert_list'),
    path('alerts/<int:pk>/acknowledge/', views.AlertAcknowledgeView.as_view(), name='cdss_alert_acknowledge'),
    path('alerts/<int:pk>/resolve/', views.AlertResolveView.as_view(), name='cdss_alert_resolve'),
    path('thresholds/', views.ThresholdListView.as_view(), name='cdss_threshold_list'),
    path('thresholds/<int:pk>/', views.ThresholdUpdateView.as_view(), name='cdss_threshold_update'),
]

"""AI image analysis API (module 9), mounted at /api/ai/ in config/urls.py."""
from django.urls import path

from . import views

urlpatterns = [
    path('studies/<int:study_id>/analyses/', views.StudyAnalysesView.as_view(), name='ai_study_analyses'),
    path('studies/<int:study_id>/report/', views.ReportView.as_view(), name='ai_study_report'),
    path('studies/<int:study_id>/report/sign/', views.ReportSignView.as_view(), name='ai_study_report_sign'),
    path('analyses/<int:pk>/', views.AnalysisDetailView.as_view(), name='ai_analysis_detail'),
    path('analyses/<int:pk>/refresh/', views.RefreshView.as_view(), name='ai_analysis_refresh'),
    path('analyses/<int:pk>/segment-masks/', views.SegmentMasksView.as_view(), name='ai_analysis_segment_masks'),
    path('analyses/<int:pk>/review/', views.ReviewView.as_view(), name='ai_analysis_review'),
    path('analyses/<int:pk>/volumetry/', views.VolumetryView.as_view(), name='ai_analysis_volumetry'),
    path('analyses/<int:pk>/segmentation/', views.SegmentationView.as_view(), name='ai_analysis_segmentation'),
    path('analyses/<int:pk>/labelmap/', views.LabelmapView.as_view(), name='ai_analysis_labelmap'),
    path('seg-files/<int:instance_id>/labelmap/', views.SegFileLabelmapView.as_view(), name='ai_seg_file_labelmap'),
]

"""
AI image analysis API (module 9), mounted at /api/ai/.

    GET  studies/<study_id>/analyses/      CT series of the study and its AI analyses
    POST studies/<study_id>/analyses/      run the AI on one series {series_instance_uid, acquisition_number?}
    GET  analyses/<pk>/                    one analysis with its lesions
    POST analyses/<pk>/refresh/            check the AI job once more (after a server restart)
    POST analyses/<pk>/review/             accept, edit or reject {decision, confirmed_liver_volume_ml?, lesions?, note?}
    GET  analyses/<pk>/segmentation/       the DICOM SEG file for the viewer
    GET  studies/<study_id>/report/        the study's radiology report (null when none)
    PUT  studies/<study_id>/report/        write the draft {findings, impression, lirads_category,
                                           vascular_invasion, extrahepatic_spread}
    POST studies/<study_id>/report/sign/   sign it (final)

Who: the radiologist runs and reviews (imaging.manage), only for patients whose scans they acquired,
as for the DICOM images. Clinical staff with imaging.view can read the results.
"""
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.audit import audit
from apps.accounts.models import AuditLog
from apps.accounts.permissions import HasCapability
from apps.accounts.rbac import get_staff_profile, has_capability
from apps.radiology.models import DicomStudy
from apps.radiology.views import radiologist_may_access_patient

from . import client, services
from .models import AIAnalysis, RadiologyReport
from .serializers import AIAnalysisSerializer, RadiologyReportSerializer, ReviewSerializer, RunSerializer

A = AuditLog.Action
ENTITY = 'ai_analysis.aianalysis'
REPORT_ENTITY = 'ai_analysis.radiologyreport'


def check_patient_access(request, patient):
    """Radiologists: only patients whose scans they acquired. Others: imaging.view."""
    staff = get_staff_profile(request.user)
    if staff is not None and staff.job_title == 'radiologist':
        if not radiologist_may_access_patient(request.user, patient):
            raise PermissionDenied('You cannot access studies outside the scans you acquired.')
    elif not has_capability(request.user, 'imaging.view'):
        raise PermissionDenied("You cannot access this patient's imaging.")


def study_for_request(request, study_id):
    study = get_object_or_404(DicomStudy.objects.select_related('patient'), pk=study_id)
    check_patient_access(request, study.patient)
    return study


def analysis_for_request(request, pk):
    analysis = get_object_or_404(AIAnalysis.objects.select_related('study__patient'), pk=pk)
    check_patient_access(request, analysis.study.patient)
    return analysis


def bad_request(exc):
    return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class StudyAnalysesView(APIView):
    def get_permissions(self):
        cap = 'imaging.manage' if self.request.method == 'POST' else 'imaging.view'
        return [IsAuthenticated(), HasCapability(cap)()]

    def get(self, request, study_id):
        study = study_for_request(request, study_id)
        analyses = study.ai_analyses.select_related('requested_by__user', 'reviewed_by__user').prefetch_related('lesions')
        return Response({'series': services.ct_series(study),
                         'analyses': AIAnalysisSerializer(analyses, many=True).data})

    def post(self, request, study_id):
        study = study_for_request(request, study_id)
        data = RunSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                analysis = services.request_analysis(study, get_staff_profile(request.user),
                                                     data.validated_data['series_instance_uid'],
                                                     data.validated_data['acquisition_number'])
                audit(request, A.CREATE, ENTITY, entity_id=analysis.pk, patient=study.patient,
                      changes={'series_instance_uid': analysis.series_instance_uid,
                               'acquisition_number': analysis.acquisition_number})
        except services.AnalysisError as exc:
            return bad_request(exc)
        return Response(AIAnalysisSerializer(analysis).data, status=status.HTTP_201_CREATED)


class AnalysisDetailView(APIView):
    permission_classes = [IsAuthenticated, HasCapability('imaging.view')]

    def get(self, request, pk):
        return Response(AIAnalysisSerializer(analysis_for_request(request, pk)).data)


class RefreshView(APIView):
    permission_classes = [IsAuthenticated, HasCapability('imaging.manage')]

    def post(self, request, pk):
        analysis = analysis_for_request(request, pk)
        try:
            services.refresh(analysis)
        except services.AnalysisError as exc:
            return bad_request(exc)
        except client.AIServiceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(AIAnalysisSerializer(analysis).data)


class ReviewView(APIView):
    permission_classes = [IsAuthenticated, HasCapability('imaging.manage')]

    def post(self, request, pk):
        analysis = analysis_for_request(request, pk)
        data = ReviewSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        before = analysis.review_status
        try:
            with transaction.atomic():
                services.review(analysis, get_staff_profile(request.user), v['decision'],
                                v.get('confirmed_liver_volume_ml'), v['lesions'], v['note'], v['classifications'])
                audit(request, A.STATUS_CHANGE, ENTITY, entity_id=analysis.pk, patient=analysis.study.patient,
                      changes={'review_status': [before, analysis.review_status],
                               'confirmed_liver_volume_ml': str(analysis.confirmed_liver_volume_ml),
                               'lesions': [{'lesion_no': l.lesion_no, 'review_status': l.review_status,
                                            'confirmed_diameter_mm': str(l.confirmed_diameter_mm),
                                            'lirads_category': l.lirads_category}
                                           for l in analysis.lesions.all()]},
                      reason=v['note'])
        except services.AnalysisError as exc:
            return bad_request(exc)
        return Response(AIAnalysisSerializer(analysis).data)


class SegmentationView(APIView):
    permission_classes = [IsAuthenticated, HasCapability('imaging.view')]

    def get(self, request, pk):
        analysis = analysis_for_request(request, pk)
        if not analysis.seg_file:
            raise ValidationError({'detail': 'This analysis has no DICOM SEG (not finished, or the input was not DICOM).'})
        analysis.seg_file.open('rb')
        return FileResponse(analysis.seg_file, as_attachment=True, filename=f'ai-analysis-{analysis.pk}-seg.dcm',
                            content_type='application/dicom')


class ReportView(APIView):
    def get_permissions(self):
        cap = 'imaging.manage' if self.request.method == 'PUT' else 'imaging.view'
        return [IsAuthenticated(), HasCapability(cap)()]

    def get(self, request, study_id):
        study = study_for_request(request, study_id)
        report = RadiologyReport.objects.filter(study=study).select_related('radiologist__user').first()
        return Response(RadiologyReportSerializer(report).data if report else None)

    def put(self, request, study_id):
        study = study_for_request(request, study_id)
        data = RadiologyReportSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                existed = RadiologyReport.objects.filter(study=study).exists()
                report, changes = services.save_report(study, get_staff_profile(request.user), data.validated_data)
                audit(request, A.UPDATE if existed else A.CREATE, REPORT_ENTITY, entity_id=report.pk,
                      patient=study.patient, changes=changes)
        except services.AnalysisError as exc:
            return bad_request(exc)
        return Response(RadiologyReportSerializer(report).data)


class ReportSignView(APIView):
    permission_classes = [IsAuthenticated, HasCapability('imaging.manage')]

    def post(self, request, study_id):
        study = study_for_request(request, study_id)
        try:
            with transaction.atomic():
                report = services.sign_report(study, get_staff_profile(request.user))
                audit(request, A.STATUS_CHANGE, REPORT_ENTITY, entity_id=report.pk, patient=study.patient,
                      changes={'status': ['draft', 'signed']})
        except services.AnalysisError as exc:
            return bad_request(exc)
        return Response(RadiologyReportSerializer(report).data)

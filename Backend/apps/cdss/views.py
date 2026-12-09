"""
Clinical Decision Support API (Module 10). Capabilities (apps/accounts/rbac.py):

    cdss.view               assessments and alerts; acknowledge alerts       clinical readers (not super admin)
    cdss.run                run an assessment, accept / override, resolve    hepatologist, transplant_surgeon
    cdss.manage_thresholds  change rule thresholds                           super_admin

Audited: running an assessment, the decision, alert status changes, threshold changes,
and opening a patient's assessments.
"""
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.audit import audit
from apps.accounts.models import AuditLog
from apps.accounts.permissions import HasCapability
from apps.accounts.rbac import get_staff_profile
from apps.registry.models import Patient

from . import services
from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert
from .serializers import (
    CDSSAssessmentSerializer, CDSSThresholdSerializer, ClinicalAlertSerializer, DecisionSerializer,
    RunAssessmentSerializer,
)

A = AuditLog.Action


class Pagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def _bad(detail):
    return Response({'detail': str(detail)}, status=status.HTTP_400_BAD_REQUEST)


def _assessments():
    return (CDSSAssessment.objects
            .select_related('run_by__user', 'decided_by__user')
            .prefetch_related('alerts__patient', 'alerts__acknowledged_by__user'))


# --------------------------------------------------------------------------- assessments

class PatientAssessmentsView(APIView):
    """
    GET  /api/cdss/patients/<patient_id>/assessments/   the patient's assessments, newest first (cdss.view)
    POST /api/cdss/patients/<patient_id>/assessments/   {on_dialysis} run a new one (cdss.run)
    """

    def get_permissions(self):
        cap = 'cdss.run' if self.request.method == 'POST' else 'cdss.view'
        return [IsAuthenticated(), HasCapability(cap)()]

    def get(self, request, patient_id):
        patient = get_object_or_404(Patient, pk=patient_id)
        paginator = Pagination()
        page = paginator.paginate_queryset(_assessments().filter(patient=patient), request, view=self)
        audit(request, A.VIEW, 'cdss.cdssassessment', patient=patient)
        return paginator.get_paginated_response(CDSSAssessmentSerializer(page, many=True).data)

    def post(self, request, patient_id):
        patient = get_object_or_404(Patient, pk=patient_id)
        ser = RunAssessmentSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            assessment = services.run_assessment(patient, get_staff_profile(request.user),
                                                 on_dialysis=ser.validated_data['on_dialysis'])
        except services.CDSSError as exc:
            return _bad(exc)
        audit(request, A.CREATE, 'cdss.cdssassessment', entity_id=assessment.pk, patient=patient)
        return Response(CDSSAssessmentSerializer(_assessments().get(pk=assessment.pk)).data,
                        status=status.HTTP_201_CREATED)


class AssessmentDetailView(generics.RetrieveAPIView):
    """GET /api/cdss/assessments/<id>/   (cdss.view)"""
    serializer_class = CDSSAssessmentSerializer
    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get_queryset(self):
        return _assessments()


class AssessmentDecisionView(APIView):
    """POST /api/cdss/assessments/<id>/decide/  {decision: accepted|overridden, decision_reason}  (cdss.run)"""
    permission_classes = [IsAuthenticated, HasCapability('cdss.run')]

    def post(self, request, pk):
        assessment = get_object_or_404(CDSSAssessment, pk=pk)
        ser = DecisionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            services.decide(assessment, get_staff_profile(request.user), ser.validated_data['decision'],
                            ser.validated_data['decision_reason'])
        except services.CDSSError as exc:
            return _bad(exc)
        audit(request, A.UPDATE, 'cdss.cdssassessment', entity_id=assessment.pk, patient=assessment.patient,
              changes={'decision': {'from': '', 'to': assessment.decision}}, reason=assessment.decision_reason)
        return Response(CDSSAssessmentSerializer(_assessments().get(pk=assessment.pk)).data)


# --------------------------------------------------------------------------- alerts

class AlertListView(generics.ListAPIView):
    """GET /api/cdss/alerts/?patient=&status=&severity=   (cdss.view). Default: active (open + acknowledged)."""
    serializer_class = ClinicalAlertSerializer
    pagination_class = Pagination
    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get_queryset(self):
        qs = ClinicalAlert.objects.select_related('patient', 'acknowledged_by__user')
        p = self.request.query_params
        if p.get('patient', '').isdigit():
            qs = qs.filter(patient_id=int(p['patient']))
        if p.get('status') in ClinicalAlert.Status.values:
            qs = qs.filter(status=p['status'])
        elif p.get('status') != 'all':
            qs = qs.filter(status__in=services.ACTIVE_ALERT_STATUSES)
        if p.get('severity') in ClinicalAlert.Severity.values:
            qs = qs.filter(severity=p['severity'])
        return qs


class _AlertActionView(APIView):
    action_fn = None

    def post(self, request, pk):
        alert = get_object_or_404(ClinicalAlert, pk=pk)
        old = alert.status
        try:
            type(self).action_fn(alert, get_staff_profile(request.user))
        except services.CDSSError as exc:
            return _bad(exc)
        audit(request, A.STATUS_CHANGE, 'cdss.clinicalalert', entity_id=alert.pk, patient=alert.patient,
              changes={'status': {'from': old, 'to': alert.status}})
        return Response(ClinicalAlertSerializer(alert).data)


class AlertAcknowledgeView(_AlertActionView):
    """POST /api/cdss/alerts/<id>/acknowledge/   (cdss.view)"""
    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]
    action_fn = services.acknowledge_alert


class AlertResolveView(_AlertActionView):
    """POST /api/cdss/alerts/<id>/resolve/   (cdss.run)"""
    permission_classes = [IsAuthenticated, HasCapability('cdss.run')]
    action_fn = services.resolve_alert


# --------------------------------------------------------------------------- thresholds

class ThresholdListView(generics.ListAPIView):
    """GET /api/cdss/thresholds/   (cdss.view or cdss.manage_thresholds)"""
    serializer_class = CDSSThresholdSerializer
    queryset = CDSSThreshold.objects.select_related('updated_by__user')
    permission_classes = [IsAuthenticated, HasCapability('cdss.view', 'cdss.manage_thresholds')]


class ThresholdUpdateView(APIView):
    """PATCH /api/cdss/thresholds/<id>/  {value}   (cdss.manage_thresholds)"""
    permission_classes = [IsAuthenticated, HasCapability('cdss.manage_thresholds')]

    def patch(self, request, pk):
        row = get_object_or_404(CDSSThreshold, pk=pk)
        ser = CDSSThresholdSerializer(row, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        if 'value' not in ser.validated_data:
            return _bad('Send the new value.')
        old = services.update_threshold(row, get_staff_profile(request.user), ser.validated_data['value'])
        audit(request, A.UPDATE, 'cdss.cdssthreshold', entity_id=row.pk,
              changes={row.rule_name: {'from': str(old), 'to': str(row.value)}})
        return Response(CDSSThresholdSerializer(row).data)

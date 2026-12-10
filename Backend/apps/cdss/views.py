"""
Clinical decision support API (module 10), under /api/cdss/. Permissions (apps/accounts/rbac.py):

    cdss.view                       summary, history, detail, donor comparison, alerts
                                    hepatologist, transplant_surgeon, radiologist, coordinator
    cdss.run / cdss.decide          recalculate; accept or override        hepatologist, transplant_surgeon
    cdss.acknowledge                acknowledge any alert                   hepatologist, transplant_surgeon
    cdss.acknowledge_missing_test   acknowledge missing-test alerts only    coordinator
    cdss.thresholds                 view and edit thresholds                super_admin

Patients, donors and billing admins get nothing. Object-level: doctors see only patients they are
allowed to see in the registry (registry.views.patients_visible_to).

Audit: opening a summary or an assessment (view), manual recalculation (create), decision and
acknowledgement (status_change), threshold change (update with old/new values).
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.audit import audit
from apps.accounts.models import AuditLog
from apps.accounts.permissions import HasCapability
from apps.accounts.rbac import get_staff_profile, has_capability
from apps.emr.models import Diagnosis, MedicalHistory
from apps.registry.models import Patient
from apps.registry.views import patients_visible_to
from apps.transplant.models import CaseDonor, TransplantCase

from .engine import units
from .engine.registry import SOURCES, THRESHOLD_DEFAULTS, validate_thresholds
from .models import CDSSAssessment, CDSSThreshold, ClinicalAlert
from .serializers import (
    AlertSerializer, AssessmentDetailSerializer, AssessmentSerializer, DecisionSerializer, RunSerializer,
    ThresholdUpdateSerializer,
)
from .services import collectors, daily, hooks, runner

A = AuditLog.Action
ASSESSMENT = 'cdss.cdssassessment'
ALERT = 'cdss.clinicalalert'
THRESHOLD = 'cdss.cdssthreshold'
DISCLAIMER = 'Decision support only. Clinical judgment applies.'
TREND_POINTS = 12


class CdssPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def visible_patient(request, pk):
    """The patient, or 404 when this user may not see them."""
    return get_object_or_404(patients_visible_to(request.user, Patient.objects.all()), pk=pk)


def visible_patient_ids(user):
    return patients_visible_to(user, Patient.objects.all()).values('pk')


def assessment_qs():
    return CDSSAssessment.objects.select_related('patient', 'decided_by__user')


def visible_assessments(user):
    patients = visible_patient_ids(user)
    return assessment_qs().filter(
        Q(patient__in=patients) | Q(case_donor__case__recipient__in=patients),
    ).distinct()


def current_assessments(patient):
    """Current liver assessment of the patient, plus donor checks where they are donor or recipient."""
    return list(assessment_qs().filter(
        Q(patient=patient) | Q(case_donor__case__recipient=patient), is_current=True).order_by('assessment_type', 'id'))


# --------------------------------------------------------------------------- patient summary and history

class PatientSummaryView(APIView):
    """GET /api/cdss/patients/<id>/summary/: everything the Decision Support page shows."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request, pk):
        patient = visible_patient(request, pk)
        history = collectors.lab_history(patient)
        labs = {code: {'name': units.LAB_NAMES[code], 'unit': units.TARGET_UNITS[code],
                       'points': [{'value': v.value, 'unit': v.unit, 'time': v.time, 'flag': v.flag,
                                   'result_id': v.result_id}
                                  for v in reversed(history.get(code, [])[:TREND_POINTS])]}
                for code in collectors.CDSS_CODES}
        current = current_assessments(patient)
        alerts = (ClinicalAlert.objects.filter(patient=patient).filter(ClinicalAlert.attention_q())
                  .select_related('patient', 'acknowledged_by__user'))
        weight, height = patient.weight_kg, patient.height_cm
        missing = sorted({m for a in current for r in (a.results or {}).values() for m in r.get('missing', [])})
        audit(request, A.VIEW, ASSESSMENT, patient=patient)
        return Response({
            'disclaimer': DISCLAIMER,
            'patient': {
                'id': patient.pk, 'mrn': patient.mrn, 'full_name': patient.full_name, 'sex': patient.sex,
                'date_of_birth': patient.date_of_birth, 'age': patient.age_on(), 'category': patient.category,
                'blood_group': patient.blood_group, 'weight_kg': weight, 'height_cm': height,
                'bmi': round(float(weight) / (float(height) / 100) ** 2, 1) if weight and height else None,
            },
            'medical_history': list(MedicalHistory.objects.filter(patient=patient).values(
                'history_type', 'description', 'onset_date')),
            'diagnoses': list(Diagnosis.objects.filter(patient=patient, status=Diagnosis.Status.ACTIVE).values(
                'icd10_code', 'description', 'is_primary', 'diagnosed_at')),
            'labs': labs,
            'imaging': {'available': False, 'note': 'Imaging module not available yet.'},
            'assessments': AssessmentDetailSerializer(current, many=True).data,
            'alerts': AlertSerializer(alerts, many=True).data,
            'missing': missing,
            'can_run': has_capability(request.user, 'cdss.run'),
            'can_decide': has_capability(request.user, 'cdss.decide'),
        })


class PatientAssessmentsView(APIView):
    """GET /api/cdss/patients/<id>/assessments/: history, newest first."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request, pk):
        patient = visible_patient(request, pk)
        qs = assessment_qs().filter(Q(patient=patient) | Q(case_donor__case__recipient=patient))
        paginator = CdssPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(AssessmentSerializer(page, many=True).data)


class RunAssessmentView(APIView):
    """POST /api/cdss/patients/<id>/assessments/run/ {dialysis_twice_past_week?}: manual recalculation."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.run')]

    def post(self, request, pk):
        patient = visible_patient(request, pk)
        serializer = RunSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        dialysis = serializer.validated_data.get('dialysis_twice_past_week')
        staff = get_staff_profile(request.user)
        entry = None if dialysis is None else {
            'value': dialysis, 'entered_at': timezone.now().isoformat(), 'entered_by': staff.pk if staff else None}
        current = runner.run_for_patient(patient.pk, 'manual', dialysis=entry)
        audit(request, A.CREATE, ASSESSMENT, patient=patient,
              entity_id=current[0].pk if len(current) == 1 else None)
        return Response(AssessmentDetailSerializer(current, many=True).data)


# --------------------------------------------------------------------------- one assessment

class AssessmentDetailView(APIView):
    """GET /api/cdss/assessments/<id>/: inputs, thresholds, explanations and sources."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request, pk):
        assessment = get_object_or_404(visible_assessments(request.user), pk=pk)
        audit(request, A.VIEW, ASSESSMENT, entity_id=assessment.pk, patient=assessment.patient)
        return Response({**AssessmentDetailSerializer(assessment).data, 'disclaimer': DISCLAIMER,
                         'sources': SOURCES})


class DecisionView(APIView):
    """POST /api/cdss/assessments/<id>/decision/ {decision, decision_reason}. One decision, current only."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.decide')]

    def post(self, request, pk):
        serializer = DecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            # Check visibility first, then lock the bare row: PostgreSQL refuses FOR UPDATE together with
            # DISTINCT or outer joins, which the visibility query uses (SQLite ignores FOR UPDATE).
            visible = get_object_or_404(visible_assessments(request.user), pk=pk)
            assessment = CDSSAssessment.objects.select_for_update().get(pk=visible.pk)
            if assessment.decision is not None:
                return Response({'detail': 'This assessment has already been decided.'},
                                status=status.HTTP_409_CONFLICT)
            if not assessment.is_current:
                return Response({'detail': 'Newer data has produced a new assessment. Review the current one.'},
                                status=status.HTTP_409_CONFLICT)
            data = serializer.validated_data
            assessment.decision = data['decision']
            assessment.decision_reason = data.get('decision_reason', '')
            assessment.decided_by = get_staff_profile(request.user)
            assessment.decided_at = timezone.now()
            assessment.save(update_fields=['decision', 'decision_reason', 'decided_by', 'decided_at'])
        audit(request, A.STATUS_CHANGE, ASSESSMENT, entity_id=assessment.pk, patient=assessment.patient,
              changes={'decision': {'from': None, 'to': assessment.decision}}, reason=assessment.decision_reason)
        return Response(AssessmentSerializer(assessment_qs().get(pk=assessment.pk)).data)


# --------------------------------------------------------------------------- transplant case

class DonorComparisonView(APIView):
    """GET /api/cdss/cases/<id>/donor-comparison/: each candidate donor's current check side by side."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request, pk):
        case = get_object_or_404(TransplantCase.objects.select_related('recipient')
                                 .filter(recipient__in=visible_patient_ids(request.user)), pk=pk)
        donors = CaseDonor.objects.filter(case=case).select_related('donor').order_by('added_at')
        current = {a.case_donor_id: a for a in assessment_qs().filter(case_donor__case=case, is_current=True)}
        rows = []
        for cd in donors:
            assessment = current.get(cd.pk)
            checks = {}
            if assessment:
                checks = {c['code']: c for c in assessment.results['DONOR']['values']['checks']}
            rows.append({
                'case_donor_id': cd.pk, 'donor_id': cd.donor_id, 'donor_mrn': cd.donor.mrn,
                'donor_name': cd.donor.full_name, 'blood_group': cd.donor.blood_group, 'status': cd.status,
                'assessment': AssessmentSerializer(assessment).data if assessment else None,
                'checks': checks,
            })
        return Response({'case_id': case.pk, 'recipient': {'id': case.recipient_id, 'mrn': case.recipient.mrn,
                                                           'blood_group': case.recipient.blood_group,
                                                           'weight_kg': case.recipient.weight_kg},
                         'label': 'Meets configured volume and basic criteria', 'disclaimer': DISCLAIMER,
                         'donors': rows})


# --------------------------------------------------------------------------- alerts

def alerts_for(user):
    return (ClinicalAlert.objects.filter(patient__in=visible_patient_ids(user))
            .select_related('patient', 'acknowledged_by__user'))


class AlertListView(APIView):
    """
    GET /api/cdss/alerts/?status=&severity=&alert_type=&patient=
    Without status: the alerts that need attention (open, or critical and never acknowledged).
    status=all for every alert.
    """

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request):
        daily.run_daily_check_if_due()
        qs = alerts_for(request.user)
        params = request.query_params
        state = params.get('status', '')
        if state == '':
            qs = qs.filter(ClinicalAlert.attention_q())
        elif state != 'all':
            qs = qs.filter(status=state)
        for name in ('severity', 'alert_type'):
            if params.get(name):
                qs = qs.filter(**{name: params[name]})
        if params.get('patient', '').isdigit():
            qs = qs.filter(patient_id=int(params['patient']))
        paginator = CdssPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(AlertSerializer(page, many=True).data)


class AlertCountView(APIView):
    """GET /api/cdss/alerts/count/: number of alerts needing attention (navigation badge)."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.view')]

    def get(self, request):
        daily.run_daily_check_if_due()
        qs = alerts_for(request.user).filter(ClinicalAlert.attention_q())
        return Response({'count': qs.count(), 'critical': qs.filter(severity='critical').count()})


class AcknowledgeAlertView(APIView):
    """POST /api/cdss/alerts/<id>/acknowledge/. Does not resolve the alert; only changed data does."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.acknowledge', 'cdss.acknowledge_missing_test')]

    def post(self, request, pk):
        with transaction.atomic():
            alert = get_object_or_404(alerts_for(request.user).select_for_update(of=('self',)), pk=pk)
            if not has_capability(request.user, 'cdss.acknowledge') and \
                    alert.alert_type != ClinicalAlert.AlertType.MISSING_TEST:
                return Response({'detail': 'You may only acknowledge missing-test alerts.'},
                                status=status.HTTP_403_FORBIDDEN)
            if alert.acknowledged_at is not None:
                return Response({'detail': 'This alert has already been acknowledged.'},
                                status=status.HTTP_409_CONFLICT)
            old_status = alert.status
            alert.acknowledged_by = get_staff_profile(request.user)
            alert.acknowledged_at = timezone.now()
            if alert.status == ClinicalAlert.Status.OPEN:
                alert.status = ClinicalAlert.Status.ACKNOWLEDGED
            alert.save(update_fields=['acknowledged_by', 'acknowledged_at', 'status', 'updated_at'])
        audit(request, A.STATUS_CHANGE, ALERT, entity_id=alert.pk, patient=alert.patient,
              changes={'status': {'from': old_status, 'to': alert.status}})
        return Response(AlertSerializer(alert).data)


# --------------------------------------------------------------------------- thresholds (super admin)

def threshold_rows():
    stored = {t.rule_name: t for t in CDSSThreshold.objects.select_related('updated_by')}
    rows = []
    for name, (default, unit, basis) in THRESHOLD_DEFAULTS.items():
        row = stored.get(name)
        rows.append({'rule_name': name, 'value': row.value if row else Decimal(str(default)), 'unit': unit,
                     'default': default, 'basis': basis,
                     'updated_by': (row.updated_by.get_username() if row and row.updated_by else None),
                     'updated_at': row.updated_at if row else None})
    return rows


class ThresholdsView(APIView):
    """GET /api/cdss/thresholds/ · PATCH {values: {rule_name: value}}: validated, audited, re-runs all."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.thresholds')]

    def get(self, request):
        return Response(threshold_rows())

    def patch(self, request):
        serializer = ThresholdUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new = serializer.validated_data['values']
        unknown = sorted(set(new) - set(THRESHOLD_DEFAULTS))
        if unknown:
            return Response({'values': {name: 'Unknown threshold.' for name in unknown}},
                            status=status.HTTP_400_BAD_REQUEST)
        current = collectors.load_thresholds()
        merged = current | {name: float(value) for name, value in new.items()}
        errors = validate_thresholds(merged)
        if errors:
            return Response({'values': errors}, status=status.HTTP_400_BAD_REQUEST)
        changed = False
        with transaction.atomic():
            for name, value in new.items():
                if float(value) == current[name]:
                    continue
                unit = THRESHOLD_DEFAULTS[name][1]
                row, _ = CDSSThreshold.objects.get_or_create(rule_name=name, defaults={'value': value, 'unit': unit})
                row.value, row.unit, row.updated_by = value, unit, request.user
                row.save()
                audit(request, A.UPDATE, THRESHOLD, entity_id=row.pk,
                      changes={name: {'from': current[name], 'to': float(value)}})
                changed = True
            if changed:
                hooks.thresholds_changed()
        return Response(threshold_rows())


class ThresholdHistoryView(APIView):
    """GET /api/cdss/thresholds/history/: every threshold change, from the audit log."""

    permission_classes = [IsAuthenticated, HasCapability('cdss.thresholds')]

    def get(self, request):
        logs = AuditLog.objects.filter(entity_type=THRESHOLD, action=A.UPDATE)[:200]
        return Response([{'timestamp': log.timestamp, 'actor': log.actor, 'changes': log.changes} for log in logs])

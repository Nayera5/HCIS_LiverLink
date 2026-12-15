"""Views for the transplant module (Modules 11 & 12)."""
import datetime
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.audit import audit  # type: ignore
from apps.accounts.models import AuditLog, Staff  # type: ignore
from apps.accounts.rbac import get_staff_profile  # type: ignore
from apps.cdss.services import hooks as cdss_hooks  # module 10: decision support
from apps.scheduling.models import Appointment

from .models import (
    CaseDonor, ChecklistItem, CommitteeDecision,
    FollowUpPlan, FollowUpVisit, Surgery, SurgeryTeamMember, TransplantCase,
)
from .permissions import (
    CanCommitteeDecide, CanManageFollowUp, CanManageTransplant,
    CanManageTransplantDonors, CanRecordSurgery, CanReferTransplant, CanViewFollowUp, CanViewTransplant,
    CanViewOwnFollowUp,
)
from .serializers import (
    CaseDonorSerializer, CaseDonorStatusSerializer, ChecklistItemSerializer,
    ChecklistItemStatusSerializer, CommitteeDecisionCreateSerializer,
    CommitteeDecisionSerializer, FollowUpPlanSerializer,
    FollowUpPlanUpdateSerializer, FollowUpVisitCreateSerializer, FollowUpVisitSerializer,
    MyFollowUpVisitSerializer,
    SurgeryCompleteSerializer, SurgeryCreateSerializer, SurgerySerializer,
    SurgeryTeamMemberSerializer, TransplantCaseCreateSerializer,
    TransplantCaseDetailSerializer, TransplantCaseListSerializer,
    TransplantCaseStatusSerializer,
)

ENTITY = 'transplant.transplantcase'


class TransplantPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class PositiveIdMixin:
    """Validates that all URL pk parameters are positive integers (>= 1)."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        for key, val in kwargs.items():
            if key in ('pk', 'plan_pk', 'case_pk', 'id') or key.endswith('_pk'):
                try:
                    if int(val) < 1:
                        raise DRFValidationError({key: 'ID must be positive and start from 1.'})
                except (ValueError, TypeError):
                    raise DRFValidationError({key: 'ID must be an integer.'})


class StaffPickerView(generics.GenericAPIView):
    """Search active staff for transplant forms without exposing account records."""

    permission_classes = [IsAuthenticated, CanViewTransplant]

    def get(self, request):
        job_title = request.query_params.get('job_title', '').strip()
        if job_title and job_title not in Staff.JobTitle.values:
            raise DRFValidationError({
                'job_title': 'Choose a valid staff job title.',
            })

        staff = Staff.objects.select_related('user').filter(
            user__is_active=True,
        )
        if job_title:
            staff = staff.filter(job_title=job_title)
        search = request.query_params.get('search', '').strip()
        if search:
            staff = staff.filter(
                Q(user__first_name__icontains=search)
                | Q(user__last_name__icontains=search)
                | Q(user__username__icontains=search)
            )

        return Response([
            {
                'id': member.pk,
                'name': member.user.get_full_name() or member.user.username,
                'job_title': member.job_title,
                'job_title_display': member.get_job_title_display(),
                'department': member.department,
            }
            for member in staff.order_by('user__last_name', 'user__first_name', 'pk')[:100]
        ])


def _staff(request):
    return get_staff_profile(request.user)


# ───────────────────────────────────────────────────────────────────────────
# TransplantCase
# ───────────────────────────────────────────────────────────────────────────
class TransplantCaseListCreateView(generics.ListCreateAPIView):
    """
    GET  /api/transplant/cases/         list all cases
    POST /api/transplant/cases/         create a new referral
    """

    pagination_class = TransplantPagination

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), CanReferTransplant()]
        return [IsAuthenticated(), CanViewTransplant()]

    def get_queryset(self):
        TransplantCase.objects.filter(
            status=TransplantCase.Status.REFERRED,
            coordinator__isnull=False,
        ).update(status=TransplantCase.Status.UNDER_EVALUATION)

        qs = TransplantCase.objects.select_related(
            'recipient', 'referred_by__user', 'coordinator__user',
        ).prefetch_related('case_donors', 'checklist_items')
        params = self.request.query_params
        if s := params.get('search', '').strip():
            qs = qs.filter(
                Q(recipient__first_name__icontains=s)
                | Q(recipient__last_name__icontains=s)
                | Q(recipient__mrn__icontains=s)
            )
        if st := params.get('status'):
            qs = qs.filter(status=st)
        if coordinator := params.get('coordinator'):
            try:
                coordinator_id = int(coordinator)
                if coordinator_id < 1:
                    raise ValueError
            except (TypeError, ValueError):
                raise DRFValidationError({'coordinator': 'Choose a valid coordinator.'})
            qs = qs.filter(coordinator_id=coordinator_id)
        return qs

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return TransplantCaseCreateSerializer
        return TransplantCaseListSerializer

    def perform_create(self, serializer):
        case = serializer.save(staff=_staff(self.request))
        audit(self.request, AuditLog.Action.CREATE, ENTITY,
              entity_id=case.pk, patient=case.recipient)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, context={'staff': _staff(request), 'request': request},
        )
        serializer.is_valid(raise_exception=True)
        case = serializer.save()
        audit(request, AuditLog.Action.CREATE, ENTITY,
              entity_id=case.pk, patient=case.recipient)
        return Response(
            TransplantCaseDetailSerializer(case).data,
            status=status.HTTP_201_CREATED,
        )


class TransplantCaseDetailView(PositiveIdMixin, generics.RetrieveAPIView):
    """GET /api/transplant/cases/<id>/"""

    permission_classes = [IsAuthenticated, CanViewTransplant]
    serializer_class = TransplantCaseDetailSerializer

    def get_queryset(self):
        TransplantCase.objects.filter(
            status=TransplantCase.Status.REFERRED,
            coordinator__isnull=False,
        ).update(status=TransplantCase.Status.UNDER_EVALUATION)
        return TransplantCase.objects.select_related(
            'recipient', 'referred_by__user', 'coordinator__user',
        ).prefetch_related(
            'case_donors__donor', 'checklist_items',
        )


class TransplantCaseStatusView(PositiveIdMixin, generics.GenericAPIView):
    """POST /api/transplant/cases/<id>/status/  {status: "under_evaluation"}"""

    permission_classes = [IsAuthenticated, CanManageTransplant]
    serializer_class = TransplantCaseStatusSerializer
    queryset = TransplantCase.objects.all()

    @transaction.atomic
    def post(self, request, pk):
        case = generics.get_object_or_404(
            TransplantCase.objects.select_for_update(), pk=pk,
        )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data['status']

        staff = _staff(request)
        if staff is None:
            raise DRFValidationError({'status': 'A staff profile is required.'})

        is_assigned_coordinator = (
            staff.job_title == Staff.JobTitle.TRANSPLANT_COORDINATOR
            and case.coordinator_id == staff.pk
        )

        if new_status == TransplantCase.Status.UNDER_EVALUATION:
            raise DRFValidationError({
                'status': 'Under evaluation is assigned automatically when a coordinator is assigned to the case.'
            })

        if new_status in (
            TransplantCase.Status.CLOSED,
            TransplantCase.Status.FOLLOW_UP,
        ):
            if not is_assigned_coordinator:
                raise DRFValidationError({
                    'status': 'Only the coordinator assigned to this case can close it or move it to follow-up.'
                })
            if new_status == TransplantCase.Status.FOLLOW_UP:
                if case.status != TransplantCase.Status.TRANSPLANTED:
                    raise DRFValidationError({
                        'status': 'The case must be transplanted before it can enter follow-up.'
                    })

        if new_status == TransplantCase.Status.COMMITTEE_REVIEW:
            if not is_assigned_coordinator:
                raise DRFValidationError({
                    'status': 'Only the coordinator assigned to this case can move it to committee review.'
                })

        try:
            case.transition_to(new_status)
        except DjangoValidationError as exc:
            raise DRFValidationError(exc.message_dict if hasattr(exc, 'message_dict') else exc.messages)
        audit(request, AuditLog.Action.STATUS_CHANGE, ENTITY,
              entity_id=case.pk, patient=case.recipient)
        return Response(TransplantCaseDetailSerializer(case).data)


class TransplantCaseUpdateView(PositiveIdMixin, generics.UpdateAPIView):
    """PATCH /api/transplant/cases/<id>/  (update coordinator, etc.)"""

    permission_classes = [IsAuthenticated, CanManageTransplant]
    queryset = TransplantCase.objects.all()
    http_method_names = ['patch', 'head', 'options']

    class _Serializer(TransplantCaseDetailSerializer):
        class Meta(TransplantCaseDetailSerializer.Meta):
            read_only_fields = [
                f for f in TransplantCaseDetailSerializer.Meta.read_only_fields
                if f not in ('coordinator_detail',)
            ]

    def get_serializer_class(self):
        return self._Serializer

    def partial_update(self, request, *args, **kwargs):
        case = self.get_object()
        allowed = {'coordinator'}
        data = {k: v for k, v in request.data.items() if k in allowed}
        previous_coordinator_id = case.coordinator_id
        if 'coordinator' in data:
            raw_id = data['coordinator']
            if raw_id in (None, ''):
                case.coordinator = None
            else:
                try:
                    coordinator_id = int(raw_id)
                except (TypeError, ValueError):
                    raise DRFValidationError({'coordinator': 'Choose a valid coordinator.'})
                coordinator = Staff.objects.filter(
                    pk=coordinator_id,
                    job_title=Staff.JobTitle.TRANSPLANT_COORDINATOR,
                    user__is_active=True,
                ).first()
                if coordinator is None:
                    raise DRFValidationError({
                        'coordinator': 'Choose an active transplant coordinator.',
                    })
                case.coordinator = coordinator
            if case.coordinator_id != previous_coordinator_id:
                case.save(update_fields=['coordinator_id', 'updated_at'])
                if (
                    case.status == TransplantCase.Status.REFERRED
                    and case.coordinator_id is not None
                ):
                    try:
                        case.transition_to(TransplantCase.Status.UNDER_EVALUATION)
                    except DjangoValidationError as exc:
                        raise DRFValidationError(
                            exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
                        )
                audit(
                    request, AuditLog.Action.UPDATE, ENTITY,
                    entity_id=case.pk, patient=case.recipient,
                )
        return Response(TransplantCaseDetailSerializer(case).data)


# ───────────────────────────────────────────────────────────────────────────
# CaseDonor
# ───────────────────────────────────────────────────────────────────────────
class CaseDonorListCreateView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET  /api/transplant/cases/<case_pk>/donors/
    POST /api/transplant/cases/<case_pk>/donors/
    """

    permission_classes = [IsAuthenticated, CanManageTransplantDonors]
    serializer_class = CaseDonorSerializer

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), CanManageTransplantDonors()]
        return [IsAuthenticated(), CanViewTransplant()]

    def get_queryset(self):
        return CaseDonor.objects.filter(
            case_id=self.kwargs['case_pk'],
        ).select_related('donor')

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        generics.get_object_or_404(
            TransplantCase.objects.select_related('recipient').select_for_update(),
            pk=self.kwargs['case_pk'],
        )
        data = {**request.data, 'case': self.kwargs['case_pk']}
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        case_donor = serializer.save()
        audit(
            self.request, AuditLog.Action.CREATE, 'transplant.casedonor',
            entity_id=case_donor.pk, patient=case_donor.case.recipient,
        )
        cdss_hooks.case_donor_changed(case_donor)


class CaseDonorDetailView(PositiveIdMixin, generics.RetrieveAPIView):
    """GET /api/transplant/donors/<id>/"""

    permission_classes = [IsAuthenticated, CanViewTransplant]
    serializer_class = CaseDonorSerializer
    queryset = CaseDonor.objects.select_related('donor')


class CaseDonorStatusView(PositiveIdMixin, generics.GenericAPIView):
    """POST /api/transplant/donors/<id>/status/  {status: "approved"}"""

    permission_classes = [IsAuthenticated, CanManageTransplantDonors]
    serializer_class = CaseDonorStatusSerializer
    queryset = CaseDonor.objects.all()

    def post(self, request, pk):
        cd = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cd.status = serializer.validated_data['status']
        cd.save(update_fields=['status'])
        audit(
            request, AuditLog.Action.STATUS_CHANGE, 'transplant.casedonor',
            entity_id=cd.pk, patient=cd.case.recipient,
        )
        cdss_hooks.case_donor_changed(cd)
        return Response(CaseDonorSerializer(cd).data)


class ABOCheckView(PositiveIdMixin, generics.GenericAPIView):
    """GET /api/transplant/donors/<id>/abo-check/"""

    permission_classes = [IsAuthenticated, CanViewTransplant]
    queryset = CaseDonor.objects.select_related('donor', 'case__recipient')

    def get(self, request, pk):
        cd = self.get_object()
        cd.calculate_abo()
        cd.save(update_fields=['abo_compatible'])
        return Response({
            'donor_blood_group': cd.donor.blood_group,
            'recipient_blood_group': cd.case.recipient.blood_group,
            'abo_compatible': cd.abo_compatible,
        })


# ───────────────────────────────────────────────────────────────────────────
# ChecklistItem
# ───────────────────────────────────────────────────────────────────────────
class ChecklistItemListCreateView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET  /api/transplant/cases/<case_pk>/checklist/
    POST /api/transplant/cases/<case_pk>/checklist/
    """

    permission_classes = [IsAuthenticated, CanManageTransplant]
    serializer_class = ChecklistItemSerializer

    def get_queryset(self):
        return ChecklistItem.objects.filter(
            case_id=self.kwargs['case_pk'],
        ).select_related('patient')

    def create(self, request, *args, **kwargs):
        data = {**request.data, 'case': self.kwargs['case_pk']}
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        item = serializer.save()
        audit(
            self.request, AuditLog.Action.CREATE, 'transplant.checklistitem',
            entity_id=item.pk, patient=item.patient,
        )
        cdss_hooks.checklist_item_changed(item)


class ChecklistItemDetailView(PositiveIdMixin, generics.RetrieveUpdateDestroyAPIView):
    """GET/PATCH/DELETE /api/transplant/checklist/<id>/"""

    permission_classes = [IsAuthenticated, CanManageTransplant]
    serializer_class = ChecklistItemSerializer
    queryset = ChecklistItem.objects.all()

    def perform_update(self, serializer):
        item = serializer.save()
        audit(
            self.request, AuditLog.Action.UPDATE, 'transplant.checklistitem',
            entity_id=item.pk, patient=item.patient,
        )
        cdss_hooks.checklist_item_changed(item)

    def perform_destroy(self, instance):
        audit(
            self.request, AuditLog.Action.DELETE, 'transplant.checklistitem',
            entity_id=instance.pk, patient=instance.patient,
        )
        cdss_hooks.checklist_item_changed(instance)
        instance.delete()


class ChecklistItemStatusView(PositiveIdMixin, generics.GenericAPIView):
    """POST /api/transplant/checklist/<id>/status/  {status: "done"}"""

    permission_classes = [IsAuthenticated, CanManageTransplant]
    serializer_class = ChecklistItemStatusSerializer
    queryset = ChecklistItem.objects.all()

    def post(self, request, pk):
        item = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data['status']
        if new_status == 'done':
            item.mark_done()
        elif new_status == 'waived':
            item.mark_waived()
        else:
            item.status = 'pending'
            item.completed_at = None
            item.save(update_fields=['status', 'completed_at'])
        audit(
            request, AuditLog.Action.STATUS_CHANGE, 'transplant.checklistitem',
            entity_id=item.pk, patient=item.patient,
        )
        cdss_hooks.checklist_item_changed(item)
        return Response(ChecklistItemSerializer(item).data)


# ───────────────────────────────────────────────────────────────────────────
# CommitteeDecision
# ───────────────────────────────────────────────────────────────────────────
class CommitteeDecisionListCreateView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET  /api/transplant/cases/<case_pk>/decisions/
    POST /api/transplant/cases/<case_pk>/decisions/
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), CanCommitteeDecide()]
        return [IsAuthenticated(), CanViewTransplant()]

    def get_queryset(self):
        return CommitteeDecision.objects.filter(
            case_id=self.kwargs['case_pk'],
        ).select_related('recorded_by__user').prefetch_related('members__staff__user')

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return CommitteeDecisionCreateSerializer
        return CommitteeDecisionSerializer

    def create(self, request, *args, **kwargs):
        serializer = CommitteeDecisionCreateSerializer(
            data={**request.data, 'case': self.kwargs['case_pk']},
            context={'staff': _staff(request), 'request': request},
        )
        serializer.is_valid(raise_exception=True)
        decision = serializer.save()
        # CDSS spec §9: keep which decision-support assessments the committee had in front of it.
        decision.cdss_assessment_ids = cdss_hooks.current_assessment_ids(decision.case)
        decision.save(update_fields=['cdss_assessment_ids'])
        audit(request, AuditLog.Action.CREATE, 'transplant.committeedecision',
              entity_id=decision.pk)
        return Response(
            CommitteeDecisionSerializer(decision).data,
            status=status.HTTP_201_CREATED,
        )


class CommitteeDecisionDetailView(PositiveIdMixin, generics.RetrieveAPIView):
    """GET /api/transplant/decisions/<id>/"""

    permission_classes = [IsAuthenticated, CanViewTransplant]
    serializer_class = CommitteeDecisionSerializer
    queryset = CommitteeDecision.objects.select_related(
        'recorded_by__user',
    ).prefetch_related('members__staff__user')


# ───────────────────────────────────────────────────────────────────────────
# Surgery
# ───────────────────────────────────────────────────────────────────────────
class SurgeryListCreateView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET  /api/transplant/cases/<case_pk>/surgeries/
    POST /api/transplant/cases/<case_pk>/surgeries/
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), CanRecordSurgery()]
        return [IsAuthenticated(), CanViewTransplant()]

    def get_queryset(self):
        return Surgery.objects.filter(
            case_id=self.kwargs['case_pk'],
        ).select_related(
            'case_donor__donor', 'lead_surgeon__user',
        ).prefetch_related('team_members__staff__user')

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return SurgeryCreateSerializer
        return SurgerySerializer

    def create(self, request, *args, **kwargs):
        data = {**request.data, 'case': self.kwargs['case_pk']}
        serializer = SurgeryCreateSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        surgery = serializer.save()
        audit(request, AuditLog.Action.CREATE, 'transplant.surgery',
              entity_id=surgery.pk)
        return Response(
            SurgerySerializer(surgery).data,
            status=status.HTTP_201_CREATED,
        )


class SurgeryDetailView(PositiveIdMixin, generics.RetrieveUpdateAPIView):
    """GET/PATCH /api/transplant/surgeries/<id>/"""

    permission_classes = [IsAuthenticated, CanRecordSurgery]
    serializer_class = SurgerySerializer
    queryset = Surgery.objects.select_related(
        'case_donor__donor', 'lead_surgeon__user',
    ).prefetch_related('team_members__staff__user')
    http_method_names = ['get', 'patch', 'head', 'options']

    def partial_update(self, request, *args, **kwargs):
        surgery = self.get_object()
        allowed = {'scheduled_at', 'operating_room', 'graft_type'}
        data = {key: value for key, value in request.data.items() if key in allowed}
        serializer = self.get_serializer(surgery, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        surgery = serializer.save()
        if data:
            audit(
                request, AuditLog.Action.UPDATE, 'transplant.surgery',
                entity_id=surgery.pk, patient=surgery.case.recipient,
            )
        return Response(SurgerySerializer(surgery).data)


class SurgeryCompleteView(PositiveIdMixin, generics.GenericAPIView):
    """POST /api/transplant/surgeries/<id>/complete/"""

    permission_classes = [IsAuthenticated, CanRecordSurgery]
    serializer_class = SurgeryCompleteSerializer
    queryset = Surgery.objects.all()

    def post(self, request, pk):
        surgery = self.get_object()
        if surgery.status == Surgery.Status.COMPLETED:
            return Response(
                {'detail': 'Surgery is already completed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if surgery.status == Surgery.Status.CANCELLED:
            return Response(
                {'detail': 'Cancelled surgery cannot be completed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Update surgical details
        for field, value in serializer.validated_data.items():
            setattr(surgery, field, value)
        surgery.complete()  # This triggers follow-up plan creation
        audit(request, AuditLog.Action.STATUS_CHANGE, 'transplant.surgery',
              entity_id=surgery.pk)
        return Response(SurgerySerializer(surgery).data)


class SurgeryTeamMemberView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET/POST /api/transplant/surgeries/<surgery_pk>/team/
    """

    permission_classes = [IsAuthenticated, CanRecordSurgery]
    serializer_class = SurgeryTeamMemberSerializer

    def get_queryset(self):
        return SurgeryTeamMember.objects.filter(
            surgery_id=self.kwargs['surgery_pk'],
        ).select_related('staff__user')

    def perform_create(self, serializer):
        surgery = get_object_or_404(Surgery, pk=self.kwargs['surgery_pk'])
        member = serializer.save(surgery=surgery)
        audit(
            self.request, AuditLog.Action.CREATE, 'transplant.surgeryteammember',
            entity_id=member.pk, patient=member.surgery.case.recipient,
        )


class SurgeryTeamMemberDeleteView(PositiveIdMixin, generics.DestroyAPIView):
    """DELETE /api/transplant/team-members/<id>/"""

    permission_classes = [IsAuthenticated, CanRecordSurgery]
    queryset = SurgeryTeamMember.objects.all()

    def perform_destroy(self, instance):
        if instance.surgery.status in ('completed', 'cancelled'):
            raise DRFValidationError({
                'detail': 'Surgical team members cannot be removed after the surgery is completed or cancelled.'
            })
        if instance.staff_id == instance.surgery.lead_surgeon_id:
            raise DRFValidationError({
                'detail': 'The lead surgeon cannot be removed from the surgical team.'
            })
        audit(
            self.request, AuditLog.Action.DELETE, 'transplant.surgeryteammember',
            entity_id=instance.pk, patient=instance.surgery.case.recipient,
        )
        instance.delete()


# ───────────────────────────────────────────────────────────────────────────
# FollowUpPlan
# ───────────────────────────────────────────────────────────────────────────
class FollowUpPlanListView(generics.ListAPIView):
    """
    GET /api/transplant/followup/plans/
    Filters: ?case=<id>&patient_role=recipient|donor&status=active|completed
    """

    permission_classes = [IsAuthenticated, CanViewFollowUp]
    serializer_class = FollowUpPlanSerializer
    pagination_class = TransplantPagination

    def get_queryset(self):
        qs = FollowUpPlan.objects.select_related('patient', 'case').prefetch_related('visits')
        params = self.request.query_params
        if case_id := params.get('case'):
            qs = qs.filter(case_id=case_id)
        if role := params.get('patient_role'):
            qs = qs.filter(patient_role=role)
        if st := params.get('status'):
            qs = qs.filter(status=st)
        return qs


class FollowUpPlanDetailView(PositiveIdMixin, generics.RetrieveUpdateAPIView):
    """GET/PATCH /api/transplant/followup/plans/<id>/"""

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [IsAuthenticated(), CanViewFollowUp()]
        return [IsAuthenticated(), CanManageFollowUp()]

    serializer_class = FollowUpPlanSerializer
    queryset = FollowUpPlan.objects.select_related('patient', 'case')
    http_method_names = ['get', 'patch', 'head', 'options']

    def partial_update(self, request, *args, **kwargs):
        serializer = FollowUpPlanUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data

        with transaction.atomic():
            plan = FollowUpPlan.objects.select_for_update().select_related(
                'patient', 'case'
            ).get(pk=self.get_object().pk)
            previous_status = plan.status
            previous_end_date = plan.end_date
            target_status = changes.get('status', plan.status)

            if (target_status == FollowUpPlan.Status.COMPLETED
                    and previous_status != FollowUpPlan.Status.COMPLETED):
                unresolved = plan.visits.exclude(
                    status__in=[
                        FollowUpVisit.Status.COMPLETED,
                        FollowUpVisit.Status.CANCELLED,
                    ],
                ).count()
                if unresolved:
                    raise DRFValidationError({
                        'status': (
                            'A follow-up plan can be completed only after every visit is '
                            f'completed or cancelled. {unresolved} visit(s) still need attention.'
                        ),
                    })

            update_fields = []
            if 'status' in changes:
                plan.status = changes['status']
                update_fields.append('status')
                if plan.status == FollowUpPlan.Status.COMPLETED and not plan.end_date:
                    plan.end_date = changes.get('end_date') or timezone.localdate()
                    update_fields.append('end_date')
            if 'end_date' in changes and 'end_date' not in update_fields:
                plan.end_date = changes['end_date']
                update_fields.append('end_date')
            if update_fields:
                plan.save(update_fields=update_fields)
                if plan.status != previous_status or plan.end_date != previous_end_date:
                    action = (AuditLog.Action.STATUS_CHANGE
                              if plan.status != previous_status
                              else AuditLog.Action.UPDATE)
                    audit(
                        request, action, 'transplant.followupplan',
                        entity_id=plan.pk, patient=plan.patient,
                    )
        return Response(FollowUpPlanSerializer(plan).data)


# ───────────────────────────────────────────────────────────────────────────
# FollowUpVisit
# ───────────────────────────────────────────────────────────────────────────
class FollowUpVisitListCreateView(PositiveIdMixin, generics.ListCreateAPIView):
    """
    GET  /api/transplant/followup/plans/<plan_pk>/visits/
    POST /api/transplant/followup/plans/<plan_pk>/visits/
    """

    pagination_class = TransplantPagination

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), CanManageFollowUp()]
        return [IsAuthenticated(), CanViewFollowUp()]

    def get_queryset(self):
        return FollowUpVisit.objects.filter(plan_id=self.kwargs['plan_pk'])

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return FollowUpVisitCreateSerializer
        return FollowUpVisitSerializer

    def create(self, request, *args, **kwargs):
        data = {**request.data, 'plan': self.kwargs['plan_pk']}
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        visit = self.perform_create(serializer)
        response_data = FollowUpVisitSerializer(visit).data
        headers = self.get_success_headers(response_data)
        return Response(response_data, status=status.HTTP_201_CREATED, headers=headers)

    def perform_create(self, serializer):
        with transaction.atomic():
            visit = serializer.save()
            audit(
                self.request, AuditLog.Action.CREATE, 'scheduling.appointment',
                entity_id=visit.appointment_id, patient=visit.plan.patient,
            )
            audit(
                self.request, AuditLog.Action.CREATE, 'transplant.followupvisit',
                entity_id=visit.pk, patient=visit.plan.patient,
            )
        return visit


class MyFollowUpVisitListView(generics.ListAPIView):
    """GET /api/transplant/followup/mine/ — future scheduled visits for the portal user."""

    permission_classes = [IsAuthenticated, CanViewOwnFollowUp]
    serializer_class = MyFollowUpVisitSerializer

    def get_queryset(self):
        return FollowUpVisit.objects.filter(
            plan__patient__user=self.request.user,
            status=FollowUpVisit.Status.SCHEDULED,
            due_date__gte=timezone.localdate(),
            appointment__status=Appointment.Status.BOOKED,
            appointment__start_time__gte=timezone.now(),
        ).select_related('plan__case', 'appointment__staff__user').order_by('due_date', 'appointment__start_time')


class FollowUpVisitDetailView(PositiveIdMixin, generics.RetrieveUpdateAPIView):
    """GET/PATCH /api/transplant/followup/visits/<id>/"""

    permission_classes = [IsAuthenticated, CanManageFollowUp]
    serializer_class = FollowUpVisitSerializer
    queryset = FollowUpVisit.objects.all()
    http_method_names = ['get', 'patch', 'head', 'options']

    def perform_update(self, serializer):
        with transaction.atomic():
            # Do not select_related('appointment') here: appointment is nullable and PostgreSQL
            # cannot apply FOR UPDATE to the nullable side of that outer join. The linked
            # appointment is locked explicitly below when the visit is being completed.
            visit = FollowUpVisit.objects.select_for_update().select_related(
                'plan__patient'
            ).get(pk=serializer.instance.pk)
            target_status = serializer.validated_data.get('status', visit.status)

            if target_status == FollowUpVisit.Status.COMPLETED and visit.appointment_id:
                appointment = Appointment.objects.select_for_update().get(pk=visit.appointment_id)
                if appointment.status in (Appointment.Status.CANCELLED, Appointment.Status.NO_SHOW):
                    raise DRFValidationError({
                        'status': 'A cancelled or no-show appointment cannot be recorded as a completed follow-up visit.',
                    })
                if appointment.status == Appointment.Status.BOOKED:
                    # Clinical completion implies that the patient attended, so preserve the
                    # appointment state machine rather than jumping directly from booked to completed.
                    appointment.status = Appointment.Status.CHECKED_IN
                    appointment.save(update_fields=['status'])
                if appointment.status == Appointment.Status.CHECKED_IN:
                    appointment.status = Appointment.Status.COMPLETED
                    appointment.save(update_fields=['status'])
                    from apps.billing.services import invoice_for_appointment

                    invoice_for_appointment(appointment)
                    audit(
                        self.request, AuditLog.Action.STATUS_CHANGE,
                        'scheduling.appointment', entity_id=appointment.pk,
                        patient=appointment.patient,
                    )
                elif appointment.status != Appointment.Status.COMPLETED:
                    raise DRFValidationError({
                        'status': 'The linked appointment is not in a state that can be completed.',
                    })

            # Use the locked row as the serializer instance so concurrent updates cannot be overwritten.
            serializer.instance = visit
            visit = serializer.save()
            audit(
                self.request, AuditLog.Action.UPDATE, 'transplant.followupvisit',
                entity_id=visit.pk, patient=visit.plan.patient,
            )


class RecoveryStatsView(PositiveIdMixin, generics.GenericAPIView):
    """
    GET /api/transplant/followup/plans/<plan_pk>/recovery/
    Returns all visits for a plan, ordered by due_date, for chart rendering.
    """

    permission_classes = [IsAuthenticated, CanViewFollowUp]

    def get(self, request, plan_pk):
        plan = FollowUpPlan.objects.get(pk=plan_pk)
        visits = plan.visits.all().order_by('due_date')
        return Response({
            'plan_id': plan.pk,
            'patient_role': plan.patient_role,
            'visits': FollowUpVisitSerializer(visits, many=True).data,
        })


# ───────────────────────────────────────────────────────────────────────────
# Case orders: the coordinator checks the doctors' lab and imaging orders
# ───────────────────────────────────────────────────────────────────────────
def _case_patients(case):
    """The recipient and every candidate donor of the case."""
    donors = [entry.donor for entry in CaseDonor.objects.filter(case=case).select_related('donor')]
    return [case.recipient, *donors]


def _report_state(order):
    """'signed', 'draft' or '' for the radiology report(s) of an acquired imaging order."""
    from apps.ai_analysis.models import RadiologyReport
    states = set(RadiologyReport.objects.filter(study__imaging_order=order).values_list('status', flat=True))
    if not states:
        return ''
    return 'signed' if states == {RadiologyReport.Status.SIGNED} else 'draft'


def _imaging_complete(order):
    from apps.radiology.models import ImagingOrder
    return order.status == ImagingOrder.Status.ACQUIRED and _report_state(order) == 'signed'


def _order_rows(case):
    from apps.labs.models import LabOrder
    from apps.radiology.models import ImagingOrder

    patients = _case_patients(case)
    roles = {p.pk: ('Recipient' if p.pk == case.recipient_id else 'Donor') for p in patients}
    ids = list(roles)
    since = case.referral_date  # only the orders placed for the transplant work-up, after the referral
    rows = []
    for order in (LabOrder.objects.filter(patient_id__in=ids, order_date__date__gte=since)
                  .select_related('patient', 'ordered_by__user').prefetch_related('results__lab_test')):
        results = list(order.results.all())
        rows.append({
            'kind': 'lab', 'id': order.pk, 'patient_id': order.patient_id,
            'patient_name': order.patient.full_name, 'role': roles[order.patient_id],
            'name': ', '.join(r.lab_test.name for r in results) or 'Lab order',
            'ordered_by': order.ordered_by.user.get_full_name() if order.ordered_by_id else '',
            'order_date': order.order_date, 'status': order.status,
            'progress': f'{sum(r.value is not None for r in results)}/{len(results)} resulted',
            'complete': order.status == LabOrder.Status.RESULTED,
        })
    for order in (ImagingOrder.objects.filter(patient_id__in=ids, order_date__date__gte=since)
                  .select_related('patient', 'ordered_by__user', 'billing_service', 'acquired_by__user')):
        progress = ''
        if order.status == ImagingOrder.Status.ACQUIRED:
            progress = {'signed': 'report signed', 'draft': 'report draft'}.get(
                _report_state(order), 'no report yet')
        rows.append({
            'kind': 'imaging', 'id': order.pk, 'patient_id': order.patient_id,
            'patient_name': order.patient.full_name, 'role': roles[order.patient_id],
            'name': order.billing_service.name,
            'ordered_by': order.ordered_by.user.get_full_name() if order.ordered_by_id else '',
            'order_date': order.order_date, 'status': order.status, 'progress': progress,
            # Finished only when the scan was taken AND its radiology report is signed.
            'complete': _imaging_complete(order),
        })
    rows.sort(key=lambda r: r['order_date'], reverse=True)
    return rows


class CaseOrdersView(PositiveIdMixin, generics.GenericAPIView):
    """GET /api/transplant/cases/<case_pk>/orders/
    The lab and imaging orders the doctors placed for the recipient and the candidate donors, with
    whether each one is finished (lab: all tests resulted; imaging: scan acquired)."""

    permission_classes = [IsAuthenticated, CanManageTransplant]

    def get(self, request, case_pk):
        case = get_object_or_404(TransplantCase, pk=case_pk)
        return Response(_order_rows(case))


class CaseOrderReRequestView(PositiveIdMixin, generics.GenericAPIView):
    """POST /api/transplant/cases/<case_pk>/orders/re-request/  {kind: lab|imaging, id, note?}
    The coordinator asks the doctor who placed an unfinished (or cancelled) order to follow it up or
    order it again. The coordinator cannot order tests: only doctors can."""

    permission_classes = [IsAuthenticated, CanManageTransplant]

    def post(self, request, case_pk):
        from apps.labs.models import LabOrder
        from apps.notifications.models import Notification, already_notified, notify
        from apps.radiology.models import ImagingOrder

        case = get_object_or_404(TransplantCase.objects.select_related('referred_by__user'), pk=case_pk)
        kind, note = request.data.get('kind'), str(request.data.get('note') or '').strip()[:500]
        model = {'lab': LabOrder, 'imaging': ImagingOrder}.get(kind)
        if model is None:
            raise DRFValidationError({'kind': 'Use "lab" or "imaging".'})
        try:
            order_id = int(request.data.get('id'))
        except (TypeError, ValueError):
            raise DRFValidationError({'id': 'Enter a valid order id.'})
        patient_ids = [p.pk for p in _case_patients(case)]
        order = get_object_or_404(model.objects.select_related('patient', 'ordered_by__user'),
                                  pk=order_id, patient_id__in=patient_ids,
                                  order_date__date__gte=case.referral_date)
        finished = (order.status == LabOrder.Status.RESULTED if kind == 'lab' else _imaging_complete(order))
        if finished:
            raise DRFValidationError({'detail': 'This order is already finished.'})

        # A scan that was taken but not reported goes to the radiologist who acquired it.
        awaiting_report = kind == 'imaging' and order.status == ImagingOrder.Status.ACQUIRED
        doctor = (order.acquired_by if awaiting_report and order.acquired_by_id else None) \
            or order.ordered_by or case.referred_by
        user = doctor.user if doctor is not None else None
        if user is None or not user.is_active:
            raise DRFValidationError({'detail': 'The ordering doctor has no active account.'})
        since = timezone.now() - datetime.timedelta(hours=24)
        if already_notified(user, Notification.Type.PENDING_TASK, order, since=since):
            raise DRFValidationError({'detail': 'The doctor was already asked about this order today.'})

        label = 'lab order' if kind == 'lab' else 'imaging order'
        if awaiting_report:
            message = (f'Transplant case #{case.pk}: the scan of imaging order #{order.pk} for '
                       f'{order.patient.full_name} was acquired but has no signed report. '
                       f'The coordinator asks you to complete and sign the report.')
        else:
            action = 'order it again' if order.status == 'cancelled' else 'follow it up'
            message = (f'Transplant case #{case.pk}: the {label} #{order.pk} for {order.patient.full_name} '
                       f'is {order.get_status_display().lower()}. The coordinator asks you to {action}.')
        if note:
            message += f' Note: {note}'
        with transaction.atomic():
            notify(user, Notification.Type.PENDING_TASK, message, title='Order re-requested', related=order)
            audit(request, AuditLog.Action.CREATE, 'notifications.notification', entity_id=order.pk,
                  patient=order.patient, reason=f'Re-request of {label} #{order.pk} (case #{case.pk})')
        return Response({'detail': f'Request sent to {user.get_full_name() or user.username}.'})

"""
Radiology API (module 7), mounted at /api/radiology/. Capabilities (apps/accounts/rbac.py):

    imaging.view         list and open imaging orders                     clinical staff (not super admin)
    imaging.order        create orders, cancel the ones they ordered      hepatologist, transplant_surgeon
    imaging.manage       scan slots; schedule, confirm, acquire, cancel   radiologist
    imaging.coordinate   remind the patient about the scan                coordinator
    self.imaging_orders  own orders: choose, move or cancel a slot        patients and donors

    orders/                        list, create
    orders/{id}/                   open
    orders/{id}/status/            scheduled (confirm) | acquired | cancelled
    orders/{id}/slots/             free slots for the order
    orders/{id}/booking/           book / move to a slot (confirmed at once)
    orders/{id}/booking/cancel/    orders/{id}/booking/no-show/
    orders/{id}/remind/
    my-orders/ , my-orders/{id}/slots|booking|booking/cancel/     the same for the patient's own orders
    slots/ , slots/{id}/           scan slots (a booked slot cannot be withdrawn or deleted)
    dicom-studies/{id}/annotations/          viewer annotations of a study: list, save (clinical staff)
    dicom-annotations/{id}/                  open, change or delete one (changes: author only)
    dicom-annotations/{id}/snapshot/         the annotated key image (PNG)
    dicom-annotations/{id}/add-to-record/    file the annotated image in the patient's record (EMR document)

Orders are never edited or deleted: a wrong order is cancelled. Every write is audited (see services.py).
"""
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, ProtectedError, Q
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_date
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from django.conf import settings
from django.core.files.base import ContentFile
from django.http import FileResponse, HttpResponse
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser

from apps.accounts.audit import audit
from apps.accounts.models import AuditLog, Staff
from apps.accounts.permissions import HasCapability
from apps.accounts.rbac import get_staff_profile, has_capability
from apps.billing.models import Invoice, InvoiceItem
from apps.notifications import events
from apps.scheduling.models import Appointment

from . import series as dicom_series
from . import services
from .models import IMAGING_ROOM_NAMES, ImagingOrder, ImagingSlot
from .models import DicomAnnotation, DicomInstance, DicomStudy
from apps.emr.models import Document
from apps.registry.models import Patient
from . import annotations as annotation_rules
from .dicom import (
    DicomValidationError, PatientIdMismatch, orthanc_upload, parse_dicom, preview_png, relink_to_patient,
)
from .serializers import (
    AvailableSlotSerializer, DicomAnnotationSerializer, ImagingOrderCreateSerializer, ImagingOrderSerializer, ImagingOrderStatusSerializer,
    ImagingSlotSerializer, MyImagingOrderSerializer, ReasonSerializer, SlotBatchSerializer, SlotChoiceSerializer,
)

A = AuditLog.Action
S = ImagingOrder.Status
V = Appointment.Status
SLOT_ENTITY = "radiology.imagingslot"


def radiologist_may_access_patient(user, patient):
    """Radiologists may view and upload only studies they acquired."""
    staff = get_staff_profile(user)
    if staff is None or staff.job_title != "radiologist":
        return False
    return ImagingOrder.objects.filter(
        patient=patient,
        status=ImagingOrder.Status.ACQUIRED,
    ).filter(
        Q(acquired_by=staff) | Q(appointments__imaging_slot__created_by=staff)
    ).exists()


def live_bookings(to_attr):
    return Prefetch("appointments", to_attr=to_attr, queryset=services.slot_bookings().select_related(
        "patient", "imaging_order").order_by("appointment_id"))


def orders():
    billed = InvoiceItem.objects.filter(imaging_order=OuterRef("pk")).exclude(invoice__status=Invoice.Status.CANCELLED)
    return (ImagingOrder.objects.select_related("patient", "ordered_by__user", "encounter", "billing_service")
            .annotate(has_active_billing_invoice=Exists(billed))
            .prefetch_related(live_bookings("_bookings")))


def may_cancel(user):
    """Returns order -> bool: the doctor who ordered it, or a radiologist."""
    manages, orders_imaging = has_capability(user, "imaging.manage"), has_capability(user, "imaging.order")
    staff = get_staff_profile(user)
    return lambda order: manages or (orders_imaging and staff is not None and order.ordered_by_id == staff.pk)


def order_data(request, pk):
    return ImagingOrderSerializer(orders().get(pk=pk), context={"may_cancel": may_cancel(request.user)}).data


def date_param(params, name):
    value = params.get(name)
    if not value:
        return None
    try:
        day = parse_date(value)
    except ValueError:
        day = None
    if day is None:
        raise ValidationError({name: "Use the format YYYY-MM-DD."})
    return day


def id_param(params, name):
    value = params.get(name, "")
    if not value:
        return None
    if not (value.isascii() and value.isdigit() and len(value) <= 9):
        raise ValidationError({name: "Enter a valid id."})
    return int(value)


def validated(serializer_class, request):
    serializer = serializer_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def lock_order(qs, pk):
    return get_object_or_404(qs.select_for_update(of=("self",)), pk=pk)


class Pagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


# ---------------------------------------------------------------- orders (staff)
class ImagingOrderListCreateView(generics.ListCreateAPIView):
    """
    GET  /api/radiology/orders/?patient=&encounter=&status=&billing_service=&booking=none|pending   (imaging.view)
         `booking` finds open orders without a slot, or with a slot waiting for confirmation.
    POST /api/radiology/orders/  {patient, billing_service, clinical_indication, encounter?}
    """

    serializer_class = ImagingOrderSerializer
    pagination_class = Pagination

    def get_permissions(self):
        cap = "imaging.order" if self.request.method == "POST" else "imaging.view"
        return [IsAuthenticated(), HasCapability(cap)()]

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "may_cancel": may_cancel(self.request.user)}

    def get_queryset(self):
        qs, params = orders(), self.request.query_params
        for name in ("patient", "encounter", "billing_service"):
            value = id_param(params, name)
            if value is not None:
                qs = qs.filter(**{f"{name}_id": value})
        if params.get("status") in S.values:
            qs = qs.filter(status=params["status"])
        if params.get("booking") in ("none", "pending"):
            booked = Exists(services.slot_bookings(imaging_order=OuterRef("pk")))
            qs = qs.filter(booked if params["booking"] == "pending" else ~booked, status=S.ORDERED)
        staff = get_staff_profile(self.request.user)
        if staff is not None and staff.job_title == "radiologist" and params.get("booking") != "none":
            # Radiologists see only orders assigned to them: acquired by them or booked into their slots.
            qs = qs.filter(
                Q(acquired_by=staff) | Q(appointments__imaging_slot__created_by=staff)
            ).distinct()
        return qs

    def create(self, request, *args, **kwargs):
        serializer = ImagingOrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        staff = get_staff_profile(request.user)
        if staff is None:
            raise PermissionDenied("Only doctors can order imaging.")
        with transaction.atomic():
            order = serializer.save(ordered_by=staff)
            audit(request, A.CREATE, services.ORDER, entity_id=order.pk, patient=order.patient)
            events.imaging_order_created(order)
        return Response(order_data(request, order.pk), status=status.HTTP_201_CREATED)


class ImagingOrderDetailView(APIView):
    """GET /api/radiology/orders/<id>/"""

    permission_classes = [IsAuthenticated, HasCapability("imaging.view")]

    def get(self, request, pk):
        get_object_or_404(ImagingOrder, pk=pk)
        return Response(order_data(request, pk))


class ImagingOrderStatusView(APIView):
    """POST /api/radiology/orders/<id>/status/  {status, reason?}"""

    permission_classes = [IsAuthenticated, HasCapability("imaging.order", "imaging.manage")]

    def post(self, request, pk):
        data = validated(ImagingOrderStatusSerializer, request)
        new_status = data["status"]
        with transaction.atomic():
            order = lock_order(ImagingOrder.objects, pk)
            allowed = (may_cancel(request.user)(order) if new_status == S.CANCELLED
                       else has_capability(request.user, "imaging.manage"))
            if not allowed:
                raise PermissionDenied("You cannot make this status change.")
            if not order.can_move_to(new_status):
                raise ValidationError({"status": f"An order that is {order.get_status_display().lower()} cannot be "
                                                 f"changed to {S(new_status).label.lower()}."})
            if new_status == S.SCHEDULED:
                services.confirm(request, order)
            elif new_status == S.ACQUIRED:
                services.acquire(request, order)
            else:
                services.cancel_order(request, order, data["reason"])
        return Response(order_data(request, pk))


class OrderSlotsView(APIView):
    """GET /api/radiology/orders/<id>/slots/?date=  free slots for the ordered service"""

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]

    def orders(self):
        return ImagingOrder.objects.all()

    def get(self, request, pk):
        order = get_object_or_404(self.orders(), pk=pk)
        if order.status not in ImagingOrder.ACTIVE_STATUSES:
            return Response([])
        slots = services.available_slots(order)
        day = date_param(request.query_params, "date")
        if day:
            slots = slots.filter(start_time__date=day)
        return Response(AvailableSlotSerializer(slots[:200], many=True).data)


class OrderBookingView(APIView):
    """
    POST orders/<id>/booking/          {slot}     book, or move the booking; confirmed at once
    POST orders/<id>/booking/cancel/   {reason}   free the slot; the order goes back to ordered
    POST orders/<id>/booking/no-show/             same, after a missed appointment
    """

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]
    action = "book"

    def post(self, request, pk):
        slot = validated(SlotChoiceSerializer, request)["slot"] if self.action == "book" else None
        reason = validated(ReasonSerializer, request)["reason"] if self.action == "cancel" else ""
        with transaction.atomic():
            order = lock_order(ImagingOrder.objects, pk)
            if self.action == "book":
                services.book(request, order, slot)
            else:
                services.release(request, order, V.CANCELLED if self.action == "cancel" else V.NO_SHOW, reason=reason)
        return Response(order_data(request, pk))


class OrderRemindView(APIView):
    """POST /api/radiology/orders/<id>/remind/  coordinator reminds the patient (at most once a day per order)."""

    permission_classes = [IsAuthenticated, HasCapability("imaging.coordinate")]

    def post(self, request, pk):
        with transaction.atomic():
            order = lock_order(ImagingOrder.objects, pk)
            if order.status not in ImagingOrder.ACTIVE_STATUSES:
                raise ValidationError({"detail": "This order is closed."})
            user = order.patient.user
            if user is None or not user.is_active:
                raise ValidationError({"detail": "The patient has no active portal account: contact them by phone."})
            if not events.imaging_coordinator_reminder(order, services.active_booking(order, lock=False)):
                raise ValidationError({"detail": "The patient was already notified about this order today."})
            audit(request, A.CREATE, "notifications.notification", entity_id=order.pk, patient=order.patient,
                  reason=f"Reminder for imaging order #{order.pk}")
        return Response({"detail": "Reminder sent."})


# ---------------------------------------------------------------- own orders (patient portal)
def own_orders(request):
    return ImagingOrder.objects.filter(patient__user=request.user)


class MyOrdersView(APIView):
    """GET /api/radiology/my-orders/"""

    permission_classes = [IsAuthenticated, HasCapability("self.imaging_orders")]

    def get(self, request):
        return Response(MyImagingOrderSerializer(orders().filter(patient__user=request.user), many=True).data)


class MyOrderSlotsView(OrderSlotsView):
    permission_classes = [IsAuthenticated, HasCapability("self.imaging_orders")]

    def orders(self):
        return own_orders(self.request)


class MyOrderBookingView(APIView):
    """POST my-orders/<id>/booking/ {slot} (choose or move) | my-orders/<id>/booking/cancel/"""

    permission_classes = [IsAuthenticated, HasCapability("self.imaging_orders")]
    action = "book"

    def post(self, request, pk):
        slot = validated(SlotChoiceSerializer, request)["slot"] if self.action == "book" else None
        with transaction.atomic():
            order = lock_order(own_orders(request), pk)
            if self.action == "book":
                services.book(request, order, slot, by_patient=True)
            else:
                services.release(request, order, V.CANCELLED, by_patient=True)
        return Response(MyImagingOrderSerializer(orders().get(pk=pk)).data)


# ---------------------------------------------------------------- scan slots (radiologist)
class ImagingRoomChoicesView(APIView):
    """GET /api/radiology/rooms/  room choices for scan slot creation."""

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]

    def get(self, request):
        return Response([{"value": room, "label": room} for room in IMAGING_ROOM_NAMES])


def slots():
    return ImagingSlot.objects.select_related("billing_service").prefetch_related(live_bookings("live_bookings"))


class ImagingSlotListCreateView(generics.ListAPIView):
    """
    GET  /api/radiology/slots/?billing_service=&date_from=&date_to=
    POST /api/radiology/slots/  {billing_service, resource_name?, date, start_time, end_time, slot_minutes, is_published}
    """

    serializer_class = ImagingSlotSerializer
    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]
    pagination_class = Pagination

    def get_queryset(self):
        qs, params = slots(), self.request.query_params
        service = id_param(params, "billing_service")
        if service is not None:
            qs = qs.filter(billing_service_id=service)
        date_from, date_to = date_param(params, "date_from"), date_param(params, "date_to")
        if date_from:
            qs = qs.filter(start_time__date__gte=date_from)
        if date_to:
            qs = qs.filter(start_time__date__lte=date_to)
        return qs

    def post(self, request):
        data = validated(SlotBatchSerializer, request)
        times, service, resource_name = data["times"], data["billing_service"], data["resource_name"]
        with transaction.atomic():
            # Serialises slot creation, so two radiologists cannot add overlapping slots at once.
            list(Staff.objects.select_for_update(no_key=True)
                 .filter(job_title=Staff.JobTitle.RADIOLOGIST).order_by("pk"))
            overlapping = ImagingSlot.objects.filter(resource_name=resource_name, start_time__lt=times[-1][1],
                                                     end_time__gt=times[0][0])
            if not resource_name:  # no named resource: only the same service is known to share it
                overlapping = overlapping.filter(billing_service=service)
            if overlapping.exists():
                raise ValidationError({"start_time": "These hours overlap existing slots for this resource."})
            staff = get_staff_profile(request.user)
            created = [ImagingSlot.objects.create(
                billing_service=service, resource_name=resource_name, start_time=start, end_time=end,
                created_by=staff, is_published=data["is_published"],
            ) for start, end in times]
            for slot in created:
                audit(request, A.CREATE, SLOT_ENTITY, entity_id=slot.pk)
        rows = slots().filter(pk__in=[slot.pk for slot in created])
        return Response(ImagingSlotSerializer(rows, many=True).data, status=status.HTTP_201_CREATED)


class ImagingSlotDetailView(APIView):
    """PATCH {is_published} publish / withdraw; DELETE a slot that was never booked."""

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]

    def lock(self, pk):
        slot = get_object_or_404(ImagingSlot.objects.select_for_update(), pk=pk)
        if services.slot_bookings(imaging_slot=slot).exists():
            raise ValidationError({"detail": "This slot is booked: move or cancel the booking first."})
        return slot

    @transaction.atomic
    def patch(self, request, pk):
        slot = self.lock(pk)
        serializer = ImagingSlotSerializer(slot, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        old, new = slot.is_published, serializer.validated_data.get("is_published", slot.is_published)
        if old != new:
            slot.is_published = new
            slot.save(update_fields=["is_published"])
            audit(request, A.UPDATE, SLOT_ENTITY, entity_id=pk, changes={"is_published": {"from": old, "to": new}})
        return Response(ImagingSlotSerializer(slots().get(pk=pk)).data)

    @transaction.atomic
    def delete(self, request, pk):
        slot = self.lock(pk)
        if slot.appointments.exists():
            raise ValidationError({"detail": "This slot was used by an earlier booking: withdraw it instead."})
        slot.delete()
        audit(request, A.DELETE, SLOT_ENTITY, entity_id=pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


def study_rows(studies):
    studies = studies.prefetch_related("instances")
    rows = []
    for study in studies:
        instances = [
            {
                "instance_id": item.instance_id,
                "sop_instance_uid": item.sop_instance_uid,
                "series_instance_uid": item.series_instance_uid,
                "series_description": item.series_description,
                "instance_number": item.instance_number,
                "rows": item.rows,
                "columns": item.columns,
                "transfer_syntax_uid": item.transfer_syntax_uid,
                "preview_url": f"/api/radiology/dicom-instances/{item.instance_id}/preview/",
                "download_url": f"/api/radiology/dicom-instances/{item.instance_id}/download/",
            }
            for item in study.instances.all()
        ]
        rows.append({
            "study_id": study.study_id,
            "study_instance_uid": study.study_instance_uid,
            "study_description": study.study_description,
            "study_date": study.study_date,
            "modality": study.modality,
            "imaging_order": study.imaging_order_id,
            "orthanc_study_id": study.orthanc_study_id,
            "created_at": study.created_at,
            "instances": instances,
        })
    return rows


class DicomStudyListView(APIView):
    """GET /api/radiology/patients/<patient_id>/dicom-studies/[?imaging_order=<id>]

    With imaging_order, only the studies linked to that order are listed."""

    permission_classes = [IsAuthenticated]

    def get(self, request, patient_id):
        patient = get_object_or_404(Patient, pk=patient_id)
        staff = get_staff_profile(request.user)
        if staff is not None and staff.job_title == "radiologist":
            if not radiologist_may_access_patient(request.user, patient):
                raise PermissionDenied("You cannot access DICOM studies outside the scans you acquired.")
        elif has_capability(request.user, "imaging.view"):
            pass
        elif has_capability(request.user, "self.imaging_orders") and patient.user_id == request.user.pk:
            pass
        else:
            raise PermissionDenied("You cannot access this patient's imaging studies.")

        studies = DicomStudy.objects.filter(patient=patient)
        order_id = request.query_params.get("imaging_order")
        if order_id not in (None, ""):
            try:
                order_id = int(order_id)
            except ValueError:
                raise ValidationError({"imaging_order": "Must be an imaging order id."})
            studies = studies.filter(imaging_order_id=order_id)
        return Response(study_rows(studies))


class UnassignedDicomStudyListView(APIView):
    """GET /api/radiology/dicom-studies/unassigned/: the caller's uploads not yet tied to a patient.

    Only used when DICOM_ALLOW_UNASSIGNED is on.
    """

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]

    def get(self, request):
        if not getattr(settings, "DICOM_ALLOW_UNASSIGNED", False):
            return Response([])
        return Response(study_rows(DicomStudy.objects.filter(patient__isnull=True, uploaded_by=request.user)))


def dicom_upload_target(request):
    """(patient, imaging_order) from an upload request, checked against the caller's rights."""
    patient_id = request.data.get("patient")
    if not patient_id and not getattr(settings, "DICOM_ALLOW_UNASSIGNED", False):
        raise ValidationError({"patient": "Choose the patient associated with this DICOM file."})

    patient = None
    if patient_id:
        try:
            patient = Patient.objects.get(pk=int(patient_id))
        except (Patient.DoesNotExist, TypeError, ValueError):
            raise ValidationError({"patient": "Choose an existing patient."})
        if not radiologist_may_access_patient(request.user, patient):
            raise PermissionDenied("You can upload DICOM files only for a patient whose scan you acquired.")

    imaging_order = None
    imaging_order_id = request.data.get("imaging_order")
    if imaging_order_id:
        try:
            imaging_order = ImagingOrder.objects.get(pk=int(imaging_order_id), patient=patient)
        except (ImagingOrder.DoesNotExist, TypeError, ValueError):
            raise ValidationError({"imaging_order": "Choose an imaging order belonging to this patient."})
        staff = get_staff_profile(request.user)
        if staff is not None and staff.job_title == "radiologist":
            owns_acquired_order = imaging_order.status == ImagingOrder.Status.ACQUIRED and (
                imaging_order.acquired_by_id == staff.pk
                or imaging_order.appointments.filter(
                    imaging_slot__created_by=staff,
                    status=Appointment.Status.COMPLETED,
                ).exists()
            )
            if not owns_acquired_order:
                raise PermissionDenied("You can upload DICOM files only for your acquired imaging order.")
    return patient, imaging_order


def wants_relink(request):
    return str(request.data.get("relink_patient", "")).lower() in ("1", "true", "yes")


def store_dicom(request, file_bytes, file_name, patient, imaging_order, relink):
    """Validate one DICOM file and store it. Returns (study, instance, relinked_from, duplicate).

    A file whose SOP Instance UID is already in the study is not stored again (duplicate=True).
    Raises ValidationError (code patient_id_mismatch when the Patient ID belongs to someone else)."""
    from django.core.files.base import ContentFile
    from io import BytesIO

    if not file_bytes:
        raise ValidationError({"file": "The uploaded DICOM file is empty."})
    relinked_from = ""
    try:
        try:
            dataset, metadata = parse_dicom(BytesIO(file_bytes), patient)
        except PatientIdMismatch as exc:
            if not relink:
                raise ValidationError({
                    "file": str(exc),
                    "code": "patient_id_mismatch",
                    "dicom_patient_id": exc.dicom_patient_id,
                })
            file_bytes, relinked_from = relink_to_patient(file_bytes, patient)
            dataset, metadata = parse_dicom(BytesIO(file_bytes), patient)

        study = None
        if metadata["study_instance_uid"]:
            study = DicomStudy.objects.filter(
                patient=patient, study_instance_uid=metadata["study_instance_uid"]).first()
            if study is not None:
                existing = study.instances.filter(sop_instance_uid=metadata["sop_instance_uid"]).first()
                if existing is not None:
                    return study, existing, "", True

        preview_png(dataset)
        orthanc_study_id, orthanc_instance_id = orthanc_upload(file_bytes)
        orthanc_study_id = orthanc_study_id or ""
    except DicomValidationError as exc:
        raise ValidationError({"file": str(exc)})

    if study is None:
        study = DicomStudy.objects.create(
            patient=patient,
            study_instance_uid=metadata["study_instance_uid"],
            uploaded_by=request.user,
            imaging_order=imaging_order,
            study_description=metadata["study_description"],
            study_date=metadata["study_date"],
            modality=metadata["modality"],
            orthanc_study_id=orthanc_study_id,
        )

    instance = DicomInstance(study=study)
    instance.file.save(file_name or "image.dcm", ContentFile(file_bytes), save=False)
    for key in (
        "series_instance_uid", "series_description", "instance_number", "rows", "columns",
        "pixel_spacing", "image_orientation_patient", "image_position_patient",
        "transfer_syntax_uid", "sop_instance_uid",
    ):
        setattr(instance, key, metadata[key])
    instance.orthanc_instance_id = orthanc_instance_id or ""
    instance.save()
    audit(
        request, A.CREATE, "radiology.dicominstance", entity_id=instance.pk, patient=patient,
        reason=f"DICOM Patient ID {relinked_from} relinked to {patient.mrn}" if relinked_from else "",
    )
    return study, instance, relinked_from, False


class DicomUploadView(APIView):
    """POST /api/radiology/dicom-upload/ multipart {patient?, imaging_order?, file, relink_patient?}

    A file whose Patient ID belongs to someone else is refused (code patient_id_mismatch)
    unless relink_patient=true: then its Patient ID is rewritten to the chosen patient's MRN
    and the original ID is recorded in the audit log.
    """

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]
    parser_classes = [MultiPartParser, FormParser]

    @transaction.atomic
    def post(self, request):
        patient, imaging_order = dicom_upload_target(request)
        uploaded = request.data.get("file")
        if uploaded is None:
            raise ValidationError({"file": "Choose a DICOM file."})
        if uploaded.size > getattr(settings, "DICOM_UPLOAD_MAX_SIZE", 50 * 1024 * 1024):
            raise ValidationError({"file": "The DICOM file exceeds the 50 MB upload limit."})

        study, instance, relinked_from, duplicate = store_dicom(
            request, uploaded.read(), uploaded.name, patient, imaging_order, wants_relink(request))
        return Response({
            "study_id": study.study_id,
            "instance_id": instance.instance_id,
            "relinked_from": relinked_from,
            "duplicate": duplicate,
            "detail": "This DICOM image was already uploaded." if duplicate else "DICOM image uploaded and validated.",
        }, status=status.HTTP_200_OK if duplicate else status.HTTP_201_CREATED)


class DicomZipUploadView(APIView):
    """POST /api/radiology/dicom-upload-zip/ multipart {patient?, imaging_order?, file (.zip), relink_patient?}

    Every DICOM file in the zip (any folder) is validated and stored like a single upload.
    Files that are not DICOM or fail validation are listed in `failed`; the others are kept.
    Slices already uploaded are skipped. A Patient ID mismatch refuses the whole zip
    (code patient_id_mismatch) unless relink_patient=true.
    """

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        import zipfile

        patient, imaging_order = dicom_upload_target(request)
        uploaded = request.data.get("file")
        if uploaded is None:
            raise ValidationError({"file": "Choose a .zip file of DICOM images."})
        max_zip = getattr(settings, "DICOM_ZIP_MAX_SIZE", 1024 * 1024 * 1024)
        if uploaded.size > max_zip:
            raise ValidationError({"file": f"The zip exceeds the {max_zip // (1024 * 1024)} MB upload limit."})
        if not zipfile.is_zipfile(uploaded):
            raise ValidationError({"file": "The file is not a valid .zip archive."})
        uploaded.seek(0)

        max_file = getattr(settings, "DICOM_UPLOAD_MAX_SIZE", 50 * 1024 * 1024)
        relink = wants_relink(request)
        stored, duplicates, failed, relinked_from, study_ids = 0, 0, [], "", set()
        with zipfile.ZipFile(uploaded) as archive:
            members = [m for m in archive.infolist()
                       if not m.is_dir() and not m.filename.startswith("__MACOSX/")
                       and not m.filename.rsplit("/", 1)[-1].startswith(".")]
            if not members:
                raise ValidationError({"file": "The zip is empty."})
            if len(members) > getattr(settings, "DICOM_ZIP_MAX_FILES", 5000):
                raise ValidationError({"file": "The zip holds too many files."})

            with transaction.atomic():
                for member in members:
                    name = member.filename.rsplit("/", 1)[-1]
                    if member.file_size > max_file:
                        failed.append({"file": member.filename, "error": "File exceeds the 50 MB limit."})
                        continue
                    try:
                        with transaction.atomic():  # one bad file does not undo the others
                            study, _, relinked, duplicate = store_dicom(
                                request, archive.read(member), name, patient, imaging_order, relink)
                    except ValidationError as exc:
                        detail = exc.detail if isinstance(exc.detail, dict) else {"file": exc.detail}
                        if str(detail.get("code", "")) == "patient_id_mismatch":
                            raise  # undo the whole zip: the radiologist must confirm the relink first
                        message = detail.get("file", "Not a valid DICOM image.")
                        failed.append({"file": member.filename,
                                       "error": str(message[0] if isinstance(message, list) else message)})
                        continue
                    study_ids.add(study.study_id)
                    relinked_from = relinked_from or relinked
                    if duplicate:
                        duplicates += 1
                    else:
                        stored += 1

        if not stored and not duplicates:
            raise ValidationError({
                "file": "No DICOM image in the zip could be uploaded.",
                "failed": failed[:20],
            })
        parts = [f"{stored} DICOM image{'s' if stored != 1 else ''} uploaded"]
        if duplicates:
            parts.append(f"{duplicates} already uploaded")
        if failed:
            parts.append(f"{len(failed)} skipped")
        return Response({
            "uploaded": stored,
            "duplicates": duplicates,
            "failed": failed,
            "study_ids": sorted(study_ids),
            "relinked_from": relinked_from,
            "detail": ", ".join(parts) + ".",
        }, status=status.HTTP_201_CREATED if stored else status.HTTP_200_OK)


def dicom_instance_for_request(request, instance_id):
    instance = get_object_or_404(
        DicomInstance.objects.select_related("study__patient"),
        pk=instance_id,
    )
    patient = instance.study.patient
    if patient is None:  # unassigned upload: only the radiologist who uploaded it
        if instance.study.uploaded_by_id == request.user.pk:
            return instance
        raise PermissionDenied("This DICOM image is not linked to a patient.")
    staff = get_staff_profile(request.user)
    if staff is not None and staff.job_title == "radiologist":
        if radiologist_may_access_patient(request.user, patient):
            return instance
        raise PermissionDenied("You cannot access DICOM images outside the scans you acquired.")
    if has_capability(request.user, "imaging.view"):
        return instance
    if has_capability(request.user, "self.imaging_orders") and patient.user_id == request.user.pk:
        return instance
    raise PermissionDenied("You cannot access this patient's DICOM images.")


def read_dicom_instance(instance):
    from pydicom import dcmread

    try:
        instance.file.open("rb")
        return dcmread(instance.file)
    except Exception as exc:
        raise ValidationError({"detail": "The DICOM image could not be read."}) from exc
    finally:
        if instance.file.closed is False:
            instance.file.close()


def dicom_study_for_request(request, study_id):
    """The study, if the caller may see its images: the same rules as dicom_instance_for_request."""
    study = get_object_or_404(DicomStudy.objects.select_related("patient"), pk=study_id)
    patient = study.patient
    if patient is None:  # unassigned upload: only the radiologist who uploaded it
        if study.uploaded_by_id == request.user.pk:
            return study
        raise PermissionDenied("This DICOM study is not linked to a patient.")
    staff = get_staff_profile(request.user)
    if staff is not None and staff.job_title == "radiologist":
        if radiologist_may_access_patient(request.user, patient):
            return study
        raise PermissionDenied("You cannot access DICOM images outside the scans you acquired.")
    if has_capability(request.user, "imaging.view"):
        return study
    if has_capability(request.user, "self.imaging_orders") and patient.user_id == request.user.pk:
        return study
    raise PermissionDenied("You cannot access this patient's DICOM images.")


def file_available(instance):
    return bool(instance.file) and instance.file.storage.exists(instance.file.name)


def series_header(instances):
    """Modality, SeriesNumber, NumberOfFrames and ImageType from the header of the series' first readable file,
    and for a DICOM SEG the series it segments (ReferencedSeriesSequence; '' when not named).

    Only the header is read (stop_before_pixels); None when no file can be read."""
    from pydicom import dcmread
    from pydicom.multival import MultiValue

    for item in instances:
        if not file_available(item):
            continue
        try:
            with item.file.open("rb") as handle:
                ds = dcmread(handle, stop_before_pixels=True)
        except Exception:
            continue
        try:
            source_series_uid = str(ds.ReferencedSeriesSequence[0].SeriesInstanceUID)
        except (AttributeError, IndexError):
            source_series_uid = ""
        image_type = ds.get("ImageType") or []
        image_type = [str(v) for v in image_type] if isinstance(image_type, (list, MultiValue)) else [str(image_type)]
        return {
            "modality": str(ds.get("Modality", "") or ""),
            "series_number": dicom_series.parse_int(ds.get("SeriesNumber")),
            "number_of_frames": dicom_series.parse_int(ds.get("NumberOfFrames")) or 1,
            "image_type": image_type,
            "source_series_uid": source_series_uid,
        }
    return None


def series_row(series_uid, items):
    """One series of a study for the viewer: metadata, support status, warnings and its ordered slices."""
    order = dicom_series.order_slices(items)
    ordered = order["instances"]
    header = series_header(ordered)
    available = {item.instance_id: file_available(item) for item in items}

    problems = []
    for syntax in sorted({item.transfer_syntax_uid for item in items}):
        problem = dicom_series.transfer_syntax_problem(syntax)
        if problem:
            problems.append(problem)
    frames = header["number_of_frames"] if header else 1
    if header and header["modality"] == "SEG":
        problems.append("This is a segmentation (DICOM SEG), not an image series. Open the CT series it was made "
                        "from: the segmentation is drawn over it (Stack, MPR and Volume rendering).")
    elif frames > 1:
        problems.append(f"Multi-frame images ({frames} frames in one file) are not supported by the viewer yet.")
    missing = sum(not ok for ok in available.values())
    if missing == len(items):
        problems.append("No image file of this series is available in storage.")

    warnings = list(order["warnings"])
    if missing and missing < len(items):
        warnings.append(f"{missing} of {len(items)} image file(s) are missing from storage.")
    if header and "LOCALIZER" in (value.upper() for value in header["image_type"]):
        warnings.append("Localizer (scout) series.")
    if len({(item.rows, item.columns) for item in items}) > 1:
        warnings.append("The slices do not all have the same size.")

    positions = order["positions"] or [None] * len(ordered)
    spacing, normal = order["spacing_mm"], order["normal"]
    volume = dicom_series.volume_eligibility(
        order, modality=header["modality"] if header else "", supported=not problems,
        unsupported_reason=" ".join(problems), available=available)
    return {
        "series_instance_uid": series_uid,
        "series_description": next((item.series_description for item in items if item.series_description), ""),
        "series_number": header["series_number"] if header else None,
        "modality": header["modality"] if header else "",
        # DICOM SEG: the series it segments, opened in its place by the viewer ('' otherwise)
        "source_series_uid": header["source_series_uid"] if header and header["modality"] == "SEG" else "",
        "image_count": len(items),
        "number_of_frames": frames,
        "transfer_syntax_uids": sorted({item.transfer_syntax_uid for item in items if item.transfer_syntax_uid}),
        "ordering": order["ordering"],
        "slice_spacing_mm": round(spacing, 4) if spacing is not None else None,
        "slice_normal": [round(c, 6) for c in normal] if normal else None,
        "supported": not problems,
        "unsupported_reason": " ".join(problems),
        "warnings": warnings,
        # MPR: whether this series alone can be built into a volume, and why not (see series.volume_eligibility)
        "volume": volume,
        "instances": [
            {
                "instance_id": item.instance_id,
                "sop_instance_uid": item.sop_instance_uid,
                "instance_number": item.instance_number,
                "rows": item.rows,
                "columns": item.columns,
                "position_mm": round(position, 4) if position is not None else None,
                "file_available": available[item.instance_id],
                "file_url": f"/api/radiology/dicom-instances/{item.instance_id}/download/",
            }
            for item, position in zip(ordered, positions)
        ],
    }


class DicomStudyDetailView(APIView):
    """GET /api/radiology/dicom-studies/<study_id>/: the study with its series and their ordered slices.

    Series are grouped by SeriesInstanceUID and listed by SeriesNumber, then description. Slice order and its
    fallbacks are described in series.py. `file_url` is the authenticated download of the original DICOM file.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, study_id):
        study = dicom_study_for_request(request, study_id)
        groups = {}
        for item in study.instances.all():
            groups.setdefault(item.series_instance_uid, []).append(item)
        rows = [series_row(uid, items) for uid, items in groups.items()]
        rows.sort(key=lambda s: (s["series_number"] is None, s["series_number"] or 0,
                                 s["series_description"].lower(), s["series_instance_uid"]))
        patient = study.patient
        return Response({
            "study": {
                "study_id": study.study_id,
                "study_instance_uid": study.study_instance_uid,
                "study_description": study.study_description,
                "study_date": study.study_date,
                "modality": study.modality,
                "imaging_order": study.imaging_order_id,
                "created_at": study.created_at,
                "patient": {"id": patient.pk, "full_name": patient.full_name, "mrn": patient.mrn,
                            "category": patient.category} if patient else None,
            },
            "series": rows,
        })


def enhancement_options(params):
    """Parse ?wc=&ww=&filter=&strength=&invert= from the preview request."""
    from .enhance import FILTERS

    def number(key, low, high):
        raw = params.get(key)
        if raw in (None, ""):
            return None
        try:
            value = float(raw)
        except ValueError:
            raise ValidationError({key: "Must be a number."})
        if not (low <= value <= high):
            raise ValidationError({key: f"Must be between {low} and {high}."})
        return value

    center = number("wc", -100000, 100000)
    width = number("ww", 1, 200000)
    if (center is None) != (width is None):
        raise ValidationError({"detail": "Send both wc and ww, or neither."})
    filter_name = params.get("filter") or "none"
    if filter_name not in FILTERS:
        raise ValidationError({"filter": f"Choose one of: {', '.join(FILTERS)}."})
    strength = number("strength", 0, 1)
    return {
        "center": center,
        "width": width,
        "filter_name": filter_name,
        "strength": 0.5 if strength is None else strength,
        "invert": params.get("invert") in ("1", "true"),
    }


class DicomPreviewView(APIView):
    """GET .../preview/?wc=40&ww=400&filter=gaussian&strength=0.5&invert=1 -> PNG."""

    permission_classes = [IsAuthenticated]

    def get(self, request, instance_id):
        instance = dicom_instance_for_request(request, instance_id)
        options = enhancement_options(request.query_params)
        dataset = read_dicom_instance(instance)
        try:
            png = preview_png(dataset, **options)
        except Exception as exc:
            raise ValidationError({"detail": "The DICOM image could not be rendered."}) from exc
        return HttpResponse(png, content_type="image/png")


class DicomInfoView(APIView):
    """GET .../info/ -> default window, pixel range, presets and filters for the viewer."""

    permission_classes = [IsAuthenticated]

    def get(self, request, instance_id):
        from .enhance import EnhancementError, image_info

        instance = dicom_instance_for_request(request, instance_id)
        dataset = read_dicom_instance(instance)
        try:
            return Response(image_info(dataset))
        except EnhancementError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class DicomInstanceDeleteView(APIView):
    """DELETE /api/radiology/dicom-instances/<instance_id>/ (radiologist: own acquired studies only)."""

    permission_classes = [IsAuthenticated, HasCapability("imaging.manage")]

    def delete(self, request, instance_id):
        instance = dicom_instance_for_request(request, instance_id)
        study = instance.study
        staff = get_staff_profile(request.user)
        owns_instance = (
            study.uploaded_by_id == request.user.pk
            or (study.imaging_order_id is not None and (
                study.imaging_order.acquired_by_id == staff.pk
                or study.imaging_order.appointments.filter(
                    imaging_slot__created_by=staff,
                ).exists()
            ))
        )
        if not owns_instance:
            raise PermissionDenied("You can remove only DICOM files you uploaded or acquired.")

        patient = study.patient
        instance_id_value = instance.pk
        stored_file = instance.file.name
        storage = instance.file.storage
        with transaction.atomic():
            instance.delete()
            # An empty study is removed unless an AI analysis or a report still points to it.
            if not study.instances.exists():
                try:
                    with transaction.atomic():
                        study.delete()
                except ProtectedError:
                    pass
            audit(request, A.DELETE, "radiology.dicominstance",
                  entity_id=instance_id_value, patient=patient)
            if stored_file:  # only once the database change is committed
                transaction.on_commit(lambda: storage.delete(stored_file))
        return Response(status=status.HTTP_204_NO_CONTENT)


class DicomDownloadView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, instance_id):
        instance = dicom_instance_for_request(request, instance_id)
        instance.file.open("rb")
        response = FileResponse(
            instance.file,
            as_attachment=True,
            filename=f"dicom-instance-{instance.instance_id}.dcm",
            content_type="application/dicom",
        )
        response["Cache-Control"] = "private, no-store"
        return response


# ---------------------------------------------------------------- viewer annotations
# Clinical staff who may open a study's images may annotate them (portal users only view images).
ANNOTATION_CAPABILITIES = ("imaging.view", "imaging.manage")
ANNOTATION_ENTITY = "radiology.dicomannotation"


def annotations():
    return DicomAnnotation.objects.select_related("study__patient", "instance", "created_by", "document")


def annotation_for_request(request, pk, *, edit=False):
    """The annotation, if the caller may open its study's images; `edit`: its author only."""
    annotation = get_object_or_404(annotations(), pk=pk)
    dicom_study_for_request(request, annotation.study_id)
    if edit and annotation.created_by_id != request.user.pk:
        raise PermissionDenied("Only the author can change or delete this annotation.")
    return annotation


def annotation_data(request, annotation):
    return DicomAnnotationSerializer(annotation, context={"request": request, "study": annotation.study}).data


def file_in_record(request, annotation):
    """Add the annotated image (key image + caption) to the patient's record as an EMR document."""
    patient = annotation.study.patient
    if patient is None:
        raise ValidationError({"detail": "This study is not linked to a patient: link it before adding to a record."})
    if not annotation.snapshot:
        raise ValidationError({"detail": "This annotation has no annotated image to add."})
    if annotation.created_by_id != request.user.pk and not has_capability(request.user, "emr.write"):
        raise PermissionDenied("Only the author or the treating doctor can add this annotation to the record.")
    try:
        png = annotation_rules.record_image(annotation)
    except (OSError, ValueError) as exc:
        raise ValidationError({"detail": "The annotated image could not be prepared."}) from exc
    title = annotation_rules.short(f"Annotated image: {annotation.title}", 255)
    document = Document.objects.create(
        patient=patient, uploaded_by=request.user, document_type=Document.DocumentType.ANNOTATED_IMAGE,
        title=title, file_path=ContentFile(png, name=f"annotated_image_{annotation.pk}.png"),
    )
    annotation.document = document
    annotation.save(update_fields=["document"])  # updated_at unchanged: the record copy is current
    audit(request, A.CREATE, "emr.document", entity_id=document.pk, patient=patient)
    return document


class DicomAnnotationListView(APIView):
    """
    GET  /api/radiology/dicom-studies/<study_id>/annotations/[?series=<SeriesInstanceUID>]
    POST the same (multipart): title, note, instance, series_instance_uid, annotations (JSON), measurements (JSON),
         snapshot (PNG of the annotated slice), add_to_record (also file it in the patient's record).
    """

    permission_classes = [IsAuthenticated, HasCapability(*ANNOTATION_CAPABILITIES)]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request, study_id):
        study = dicom_study_for_request(request, study_id)
        rows = annotations().filter(study=study)
        series = request.query_params.get("series")
        if series:
            rows = rows.filter(series_instance_uid=series)
        context = {"request": request, "study": study}
        return Response(DicomAnnotationSerializer(rows, many=True, context=context).data)

    def post(self, request, study_id):
        study = dicom_study_for_request(request, study_id)
        serializer = DicomAnnotationSerializer(data=request.data, context={"request": request, "study": study})
        serializer.is_valid(raise_exception=True)
        add_to_record = serializer.validated_data.pop("add_to_record", False)
        with transaction.atomic():
            annotation = serializer.save(study=study, created_by=request.user)
            audit(request, A.CREATE, ANNOTATION_ENTITY, entity_id=annotation.pk, patient=study.patient)
            if add_to_record:
                file_in_record(request, annotation)
        return Response(annotation_data(request, annotations().get(pk=annotation.pk)), status=status.HTTP_201_CREATED)


class DicomAnnotationDetailView(APIView):
    """GET / PATCH / DELETE /api/radiology/dicom-annotations/<pk>/ (changes: the author only).

    A copy already filed in the patient's record is never changed or removed here: it stays in the record."""

    permission_classes = [IsAuthenticated, HasCapability(*ANNOTATION_CAPABILITIES)]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request, pk):
        return Response(annotation_data(request, annotation_for_request(request, pk)))

    def patch(self, request, pk):
        annotation = annotation_for_request(request, pk, edit=True)
        old_snapshot = annotation.snapshot.name if annotation.snapshot else ""
        serializer = DicomAnnotationSerializer(annotation, data=request.data, partial=True,
                                               context={"request": request, "study": annotation.study})
        serializer.is_valid(raise_exception=True)
        add_to_record = serializer.validated_data.pop("add_to_record", False)
        with transaction.atomic():
            annotation = serializer.save()
            audit(request, A.UPDATE, ANNOTATION_ENTITY, entity_id=annotation.pk, patient=annotation.study.patient)
            if add_to_record:
                file_in_record(request, annotation)
            new_snapshot = annotation.snapshot.name if annotation.snapshot else ""
            if old_snapshot and old_snapshot != new_snapshot:
                storage = annotation.snapshot.storage
                transaction.on_commit(lambda: storage.delete(old_snapshot))
        return Response(annotation_data(request, annotations().get(pk=annotation.pk)))

    def delete(self, request, pk):
        annotation = annotation_for_request(request, pk, edit=True)
        patient = annotation.study.patient
        snapshot = annotation.snapshot.name if annotation.snapshot else ""
        storage = annotation.snapshot.storage
        with transaction.atomic():
            annotation.delete()
            audit(request, A.DELETE, ANNOTATION_ENTITY, entity_id=pk, patient=patient)
            if snapshot:
                transaction.on_commit(lambda: storage.delete(snapshot))
        return Response(status=status.HTTP_204_NO_CONTENT)


class DicomAnnotationSnapshotView(APIView):
    """GET /api/radiology/dicom-annotations/<pk>/snapshot/ -> the annotated key image (PNG)."""

    permission_classes = [IsAuthenticated, HasCapability(*ANNOTATION_CAPABILITIES)]

    def get(self, request, pk):
        annotation = annotation_for_request(request, pk)
        if not annotation.snapshot or not annotation.snapshot.storage.exists(annotation.snapshot.name):
            raise NotFound("This annotation has no annotated image.")
        return FileResponse(annotation.snapshot.open("rb"), content_type="image/png",
                            filename=f"annotation-{annotation.pk}.png")


class DicomAnnotationRecordView(APIView):
    """POST /api/radiology/dicom-annotations/<pk>/add-to-record/: file the annotated image (with its caption:
    patient, series, measurements, note) in the patient's record. Filing again after a change adds a new
    document; earlier copies stay in the record."""

    permission_classes = [IsAuthenticated, HasCapability(*ANNOTATION_CAPABILITIES)]

    def post(self, request, pk):
        annotation = annotation_for_request(request, pk)
        with transaction.atomic():
            file_in_record(request, annotation)
        return Response(annotation_data(request, annotations().get(pk=annotation.pk)), status=status.HTTP_201_CREATED)

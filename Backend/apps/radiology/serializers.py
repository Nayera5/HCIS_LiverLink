import datetime
import json

from django.core.files.base import ContentFile
from django.utils import timezone
from rest_framework import serializers

from apps.billing.models import Service
from apps.emr.models import Encounter
from apps.registry.models import Patient

from . import annotations as annotation_rules
from .models import IMAGING_ROOM_NAMES, DicomAnnotation, DicomInstance, ImagingOrder, ImagingSlot

MAX_SLOTS = 100  # per request
SERVICE_FIELDS = ["billing_service", "billing_service_code", "billing_service_name"]
BOOKING_FIELDS = ["appointment", "appointment_start", "appointment_end", "appointment_status", "booking_state"]


def imaging_service_field():
    """Active imaging services of the Billing catalog: exactly what the form's dropdown offers."""
    return serializers.PrimaryKeyRelatedField(
        queryset=Service.objects.filter(category=Service.Category.IMAGING, is_active=True),
        error_messages={"does_not_exist": "This imaging type is not available. Choose another one.",
                        "required": "Choose the imaging type.", "null": "Choose the imaging type."},
    )


class ServiceFields(serializers.Serializer):
    billing_service_code = serializers.CharField(source="billing_service.code", read_only=True)
    billing_service_name = serializers.CharField(source="billing_service.name", read_only=True)


class BookingFields(ServiceFields):
    """Labels and scan appointment. booking_state: none | pending (awaiting confirmation) | confirmed | done."""

    status_label = serializers.CharField(source="get_status_display", read_only=True)
    appointment = serializers.IntegerField(source="booking.pk", read_only=True, default=None)
    appointment_start = serializers.DateTimeField(source="booking.start_time", read_only=True, default=None)
    appointment_end = serializers.DateTimeField(source="booking.end_time", read_only=True, default=None)
    appointment_status = serializers.CharField(source="booking.status", read_only=True, default=None)
    booking_state = serializers.SerializerMethodField()

    def get_booking_state(self, order):
        if order.booking is None:
            return "none"
        return {"ordered": "pending", "scheduled": "confirmed"}.get(order.status, "done")


class ImagingOrderSerializer(BookingFields, serializers.ModelSerializer):
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    patient_mrn = serializers.CharField(source="patient.mrn", read_only=True)
    patient_has_portal = serializers.SerializerMethodField()
    ordered_by_name = serializers.SerializerMethodField()
    encounter_date = serializers.DateTimeField(source="encounter.encounter_date", read_only=True, default=None)
    can_cancel = serializers.SerializerMethodField()
    billing_state = serializers.SerializerMethodField()

    class Meta:
        model = ImagingOrder
        fields = [
            "imaging_order_id", "patient", "patient_name", "patient_mrn", "patient_has_portal",
            "encounter", "encounter_date", *BOOKING_FIELDS, "ordered_by", "ordered_by_name",
            *SERVICE_FIELDS, "clinical_indication", "status", "status_label", "order_date", "can_cancel",
            "billing_state",
        ]
        read_only_fields = fields

    def get_patient_has_portal(self, order):
        return order.patient.user_id is not None

    def get_ordered_by_name(self, order):
        user = order.ordered_by.user
        return user.get_full_name() or user.username

    def get_can_cancel(self, order):
        return order.status in ImagingOrder.ACTIVE_STATUSES and self.context["may_cancel"](order)

    def get_billing_state(self, order):
        if order.status != ImagingOrder.Status.ACQUIRED:
            return "not_ready"
        if getattr(order, "has_active_billing_invoice", False):
            return "invoiced"
        if not order.billing_service.is_active:
            return "needs_service"
        return "needs_review"


class MyImagingOrderSerializer(BookingFields, serializers.ModelSerializer):
    """What a patient sees of their own order (no clinical indication)."""

    class Meta:
        model = ImagingOrder
        fields = ["imaging_order_id", *BOOKING_FIELDS, *SERVICE_FIELDS, "status", "status_label", "order_date"]
        read_only_fields = fields


class ImagingOrderCreateSerializer(serializers.ModelSerializer):
    """`ordered_by`, `status` and `order_date` are set by the server."""

    patient = serializers.PrimaryKeyRelatedField(queryset=Patient.objects.all())
    encounter = serializers.PrimaryKeyRelatedField(
        queryset=Encounter.objects.all(), required=False, allow_null=True,
    )
    clinical_indication = serializers.CharField(max_length=2000)
    billing_service = imaging_service_field()

    class Meta:
        model = ImagingOrder
        fields = ["patient", "encounter", "billing_service", "clinical_indication"]

    def validate(self, attrs):
        encounter = attrs.get("encounter")
        if encounter and encounter.patient_id != attrs["patient"].pk:
            raise serializers.ValidationError({"encounter": "This encounter belongs to another patient."})
        return attrs


class ImagingOrderStatusSerializer(serializers.Serializer):
    """{status, reason?}. 'scheduled' confirms the booked slot; `reason` is required to cancel (audit log)."""

    status = serializers.ChoiceField(choices=ImagingOrder.Status.choices)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)

    def validate(self, attrs):
        if attrs["status"] == ImagingOrder.Status.CANCELLED and not attrs.get("reason"):
            raise serializers.ValidationError({"reason": "Write why the order is cancelled."})
        return attrs


class SlotChoiceSerializer(serializers.Serializer):
    slot = serializers.IntegerField(min_value=1, max_value=2**31 - 1)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


class AvailableSlotSerializer(serializers.ModelSerializer):
    class Meta:
        model = ImagingSlot
        fields = ["slot_id", "start_time", "end_time", "resource_name"]


class ImagingSlotSerializer(ServiceFields, serializers.ModelSerializer):
    """Radiologist's view. Only `is_published` can be changed."""

    booking = serializers.SerializerMethodField()

    class Meta:
        model = ImagingSlot
        fields = ["slot_id", *SERVICE_FIELDS, "resource_name", "start_time", "end_time",
                  "is_published", "booking"]
        read_only_fields = ["slot_id", "billing_service", "resource_name", "start_time", "end_time"]

    def get_booking(self, slot):
        if not slot.live_bookings:
            return None
        appointment = slot.live_bookings[0]
        return {"imaging_order": appointment.imaging_order_id, "patient_name": appointment.patient.full_name,
                "order_status": appointment.imaging_order.status, "status": appointment.status}


class SlotBatchSerializer(serializers.Serializer):
    """{billing_service, date, start_time, end_time, slot_minutes, is_published}: hours of one day, split into equal slots."""

    billing_service = imaging_service_field()
    resource_name = serializers.ChoiceField(choices=[(room, room) for room in IMAGING_ROOM_NAMES])
    date = serializers.DateField()
    start_time = serializers.TimeField()
    end_time = serializers.TimeField()
    slot_minutes = serializers.IntegerField(min_value=5, max_value=240)
    is_published = serializers.BooleanField(default=True)

    def validate(self, attrs):
        tz = timezone.get_current_timezone()
        start, end = (timezone.make_aware(datetime.datetime.combine(attrs["date"], attrs[name]), tz)
                      for name in ("start_time", "end_time"))
        if end <= start:
            raise serializers.ValidationError({"end_time": "End time must be after start time."})
        if start <= timezone.now():
            raise serializers.ValidationError({"date": "Scan slots must be in the future."})
        step = datetime.timedelta(minutes=attrs["slot_minutes"])
        times = []
        while start + step <= end:
            times.append((start, start + step))
            start += step
        if not times:
            raise serializers.ValidationError({"slot_minutes": "A slot cannot be longer than the working hours."})
        if len(times) > MAX_SLOTS:
            raise serializers.ValidationError({"slot_minutes": f"At most {MAX_SLOTS} slots at once."})
        attrs["times"] = times
        return attrs


# ---------------------------------------------------------------- viewer annotations
class JsonListField(serializers.Field):
    """A list of objects, sent as JSON (multipart form fields carry it as a string)."""

    def __init__(self, max_items, max_bytes, **kwargs):
        self.max_items, self.max_bytes = max_items, max_bytes
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if isinstance(data, str):
            if len(data) > self.max_bytes:
                raise serializers.ValidationError("Too much annotation data.")
            try:
                data = json.loads(data or "[]")
            except ValueError:
                raise serializers.ValidationError("Send a JSON list.")
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise serializers.ValidationError("Send a list of objects.")
        if len(data) > self.max_items:
            raise serializers.ValidationError(f"At most {self.max_items} items.")
        if len(json.dumps(data)) > self.max_bytes:
            raise serializers.ValidationError("Too much annotation data.")
        return data

    def to_representation(self, value):
        return value


class DicomAnnotationSerializer(serializers.ModelSerializer):
    """Read and write. Multipart on create (the key image is a file); `annotations` / `measurements` are JSON."""

    annotations = JsonListField(annotation_rules.MAX_ANNOTATIONS, annotation_rules.MAX_ANNOTATIONS_JSON, required=False)
    measurements = JsonListField(annotation_rules.MAX_MEASUREMENTS, 200_000, required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=20000)
    instance = serializers.PrimaryKeyRelatedField(queryset=DicomInstance.objects.all(), required=False, allow_null=True)
    snapshot = serializers.FileField(write_only=True, required=False)
    add_to_record = serializers.BooleanField(write_only=True, required=False, default=False)
    has_snapshot = serializers.SerializerMethodField()
    instance_number = serializers.CharField(source="instance.instance_number", read_only=True, default="")
    created_by_name = serializers.SerializerMethodField()
    document_title = serializers.CharField(source="document.title", read_only=True, default=None)
    can_edit = serializers.SerializerMethodField()
    record_outdated = serializers.SerializerMethodField()

    class Meta:
        model = DicomAnnotation
        fields = [
            "annotation_id", "study", "instance", "instance_number", "series_instance_uid", "title", "note",
            "annotations", "measurements", "snapshot", "has_snapshot", "add_to_record", "document", "document_title",
            "created_by", "created_by_name", "created_at", "updated_at", "can_edit", "record_outdated",
        ]
        read_only_fields = ["annotation_id", "study", "document", "created_by", "created_at", "updated_at"]

    def get_has_snapshot(self, obj):
        return bool(obj.snapshot)

    def get_created_by_name(self, obj):
        user = obj.created_by
        return (user.get_full_name() or user.get_username()) if user else ""

    def get_record_outdated(self, obj):
        """Changed since it was filed in the record: filing again adds the new version."""
        return bool(obj.document_id and obj.updated_at > obj.document.uploaded_at)

    def get_can_edit(self, obj):
        request = self.context.get("request")
        return bool(request and obj.created_by_id == request.user.pk)

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a title.")
        return value

    def validate_measurements(self, value):
        # Only the readable fields are kept: {tool, label, text} as short strings.
        return [{key: str(item.get(key, ""))[:500] for key in ("tool", "label", "text")} for item in value]

    def validate(self, attrs):
        study = self.context["study"]
        instance = attrs.get("instance")
        if instance is not None and instance.study_id != study.pk:
            raise serializers.ValidationError({"instance": "This image is not part of the study."})
        if instance is not None and not attrs.get("series_instance_uid"):
            attrs["series_instance_uid"] = instance.series_instance_uid
        snapshot = attrs.get("snapshot")
        if snapshot is not None:
            data = snapshot.read()
            try:
                annotation_rules.check_snapshot(data)
            except annotation_rules.SnapshotError as exc:
                raise serializers.ValidationError({"snapshot": str(exc)})
            attrs["snapshot"] = ContentFile(data, name="annotation.png")
        return attrs

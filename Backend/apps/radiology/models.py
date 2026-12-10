"""
Module 7 – Radiology (basic workflow). Stage 1: imaging orders (spec §4.20).

DICOM, PACS, study linking, the viewer and AI analysis are out of scope for this phase.

Differences from the spec:
- The CT-only `protocol` is replaced by `billing_service`: the examination is one imaging service of the
  Billing catalog (the only list of examinations; its price is never copied here).
- `indication` is called `clinical_indication` and is required.
- Addition: ImagingSlot, the scan times published by the radiologist, with an optional resource label.
- The scan visit is a scheduling.Appointment of type 'imaging' that points to its order and slot.
- Status becomes `acquired` by hand (spec: when the study arrives in Orthanc, which is excluded).
"""
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


IMAGING_ROOM_NAMES = ("CT Room 1", "CT Room 2")


class ImagingOrder(models.Model):
    """A doctor's request for an imaging examination."""

    class Status(models.TextChoices):
        ORDERED = "ordered", "Ordered"
        SCHEDULED = "scheduled", "Scheduled"
        ACQUIRED = "acquired", "Acquired"
        CANCELLED = "cancelled", "Cancelled"

    ACTIVE_STATUSES = (Status.ORDERED, Status.SCHEDULED)

    # Allowed status changes: current status -> statuses it may move to. (Losing or moving its booking
    # also takes a scheduled order back to ordered; see services.py.)
    TRANSITIONS = {
        Status.ORDERED: {Status.SCHEDULED, Status.ACQUIRED, Status.CANCELLED},
        Status.SCHEDULED: {Status.ACQUIRED, Status.CANCELLED},
    }

    imaging_order_id = models.AutoField(primary_key=True)
    patient = models.ForeignKey(
        "registry.Patient", on_delete=models.PROTECT,
        related_name="imaging_orders", db_column="patient_id",
    )
    # An open encounter can be deleted: the order stays, without the link.
    encounter = models.ForeignKey(
        "emr.Encounter", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="imaging_orders", db_column="encounter_id",
        help_text="Visit in which the scan was requested.",
    )
    acquired_by = models.ForeignKey(
        "accounts.Staff", null=True, blank=True, on_delete=models.PROTECT,
        related_name="acquired_imaging_orders", db_column="acquired_by",
        help_text="Radiologist who acquired this imaging study.",
    )
    ordered_by = models.ForeignKey(
        "accounts.Staff", on_delete=models.PROTECT,
        related_name="imaging_orders", db_column="ordered_by",
    )
    billing_service = models.ForeignKey(
        "billing.Service", on_delete=models.PROTECT,
        related_name="imaging_orders",
        help_text="Examination ordered: an imaging service of the Billing catalog.",
    )
    clinical_indication = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ORDERED)
    order_date = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "radiology_imaging_order"
        ordering = ["-order_date", "-imaging_order_id"]
        indexes = [
            models.Index(fields=["patient", "-order_date"], name="radiology_order_patient_idx"),
            models.Index(fields=["status", "-order_date"], name="radiology_order_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=["ordered", "scheduled", "acquired", "cancelled"]),
                                   name="radiology_order_status_valid"),
        ]

    def __str__(self):
        return f"Imaging order #{self.pk} ({self.status})"

    def can_move_to(self, new_status):
        return new_status in self.TRANSITIONS.get(self.status, set())

    @property
    def booking(self):
        """The order's live scan appointment (booked, checked in or completed), or None."""
        if not hasattr(self, "_bookings"):  # filled by views.orders() to avoid one query per row
            from apps.scheduling.models import Appointment
            return self.appointments.filter(status__in=Appointment.SLOT_HOLDING_STATUSES).first()
        return self._bookings[0] if self._bookings else None


class ImagingSlot(models.Model):
    """A time for one imaging service; patients only see published, free, future slots."""

    slot_id = models.AutoField(primary_key=True)
    billing_service = models.ForeignKey(
        "billing.Service", on_delete=models.PROTECT, related_name="imaging_slots",
        help_text="Imaging service of the Billing catalog that can be booked in this slot.",
    )
    resource_name = models.CharField(
        max_length=80, blank=True, default="",
        help_text="Scanner or room label; blank represents the default resource.",
    )
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    is_published = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        "accounts.Staff", on_delete=models.PROTECT,
        related_name="imaging_slots", db_column="created_by",
    )

    class Meta:
        db_table = "radiology_imaging_slot"
        ordering = ["start_time", "resource_name"]
        constraints = [
            models.CheckConstraint(condition=Q(end_time__gt=F("start_time")), name="radiology_slot_end_after_start"),
            models.UniqueConstraint(fields=["billing_service", "resource_name", "start_time"],
                                    name="radiology_slot_service_start_uniq"),
        ]

    def __str__(self):
        return f"Scan slot {self.start_time:%Y-%m-%d %H:%M}"


def dicom_upload_path(instance, filename):
    patient_id = getattr(instance.study, "patient_id", None) if getattr(instance, "study", None) else None
    owner = f"patient_{patient_id}" if patient_id else "unassigned"
    safe_name = timezone.now().strftime("%Y%m%d_%H%M%S") + "_" + (filename or "image.dcm")
    return f"dicom/{owner}/{timezone.now():%Y/%m}/{safe_name}"


class DicomStudy(models.Model):
    """DICOM study metadata associated with one existing LiverLink patient."""

    study_id = models.AutoField(primary_key=True)
    patient = models.ForeignKey(
        "registry.Patient", on_delete=models.PROTECT, null=True, blank=True,
        related_name="dicom_studies", db_column="patient_id",
    )
    uploaded_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        related_name="uploaded_dicom_studies", db_column="uploaded_by",
    )
    imaging_order = models.ForeignKey(
        ImagingOrder, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="dicom_studies",
    )
    study_instance_uid = models.CharField(max_length=64, blank=True)
    study_description = models.CharField(max_length=255, blank=True)
    study_date = models.CharField(max_length=16, blank=True)
    modality = models.CharField(max_length=16, blank=True)
    orthanc_study_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "radiology_dicom_study"
        ordering = ["-created_at", "-study_id"]
        indexes = [
            models.Index(fields=["patient", "-created_at"], name="radiology_dstudy_patient_idx"),
            models.Index(fields=["study_instance_uid"], name="radiology_dstudy_uid_idx"),
        ]

    def __str__(self):
        return f"DICOM study {self.study_instance_uid or self.pk}"


class DicomInstance(models.Model):
    """One preserved DICOM instance and its Orthanc/PostgreSQL metadata."""

    instance_id = models.AutoField(primary_key=True)
    study = models.ForeignKey(
        DicomStudy, on_delete=models.CASCADE,
        related_name="instances", db_column="study_id",
    )
    file = models.FileField(upload_to=dicom_upload_path, max_length=500)
    sop_instance_uid = models.CharField(max_length=64, blank=True)
    series_instance_uid = models.CharField(max_length=64, blank=True)
    series_description = models.CharField(max_length=255, blank=True)
    instance_number = models.CharField(max_length=32, blank=True)
    rows = models.PositiveIntegerField(null=True, blank=True)
    columns = models.PositiveIntegerField(null=True, blank=True)
    pixel_spacing = models.TextField(blank=True)
    image_orientation_patient = models.TextField(blank=True)
    image_position_patient = models.TextField(blank=True)
    transfer_syntax_uid = models.CharField(max_length=64, blank=True)
    orthanc_instance_id = models.CharField(max_length=64, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "radiology_dicom_instance"
        ordering = ["instance_number", "instance_id"]
        indexes = [
            models.Index(fields=["study", "uploaded_at"], name="radiology_dinstance_study_idx"),
            models.Index(fields=["sop_instance_uid"], name="radiology_dinstance_uid_idx"),
        ]

    def __str__(self):
        return f"DICOM instance {self.sop_instance_uid or self.pk}"


def annotation_snapshot_path(instance, filename):
    patient_id = getattr(instance.study, "patient_id", None)
    owner = f"patient_{patient_id}" if patient_id else "unassigned"
    return f"dicom_annotations/{owner}/{timezone.now():%Y/%m}/{filename}"


class DicomAnnotation(models.Model):
    """
    A saved set of viewer annotations on one series: the drawings and measurements (Cornerstone annotation
    geometry, restored in the viewer), a clinical note and the annotated key image (PNG, as the viewer showed it).
    `document`: the copy filed in the patient's record (an EMR document), once someone adds it there.
    """

    annotation_id = models.AutoField(primary_key=True)
    study = models.ForeignKey(DicomStudy, on_delete=models.CASCADE, related_name="annotations", db_column="study_id")
    # The key image: the slice shown when the annotation was saved.
    instance = models.ForeignKey(
        DicomInstance, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="annotations", db_column="instance_id",
    )
    series_instance_uid = models.CharField(max_length=64, blank=True)
    title = models.CharField(max_length=255)
    note = models.TextField(blank=True)
    annotations = models.JSONField(default=list, blank=True,
                                   help_text="Annotation geometry per slice, as saved by the viewer.")
    measurements = models.JSONField(default=list, blank=True,
                                    help_text="Readable measurements when saved: [{tool, label, text}].")
    snapshot = models.FileField(upload_to=annotation_snapshot_path, max_length=500, blank=True)
    document = models.ForeignKey(
        "emr.Document", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="dicom_annotations", db_column="document_id",
        help_text="The annotated image filed in the patient's record.",
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        related_name="dicom_annotations", db_column="created_by",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "radiology_dicom_annotation"
        ordering = ["-created_at", "-annotation_id"]
        indexes = [models.Index(fields=["study", "-created_at"], name="radiology_dannot_study_idx")]

    def __str__(self):
        return self.title

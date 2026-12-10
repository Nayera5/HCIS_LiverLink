import io
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image
from pydicom import dcmread
from pydicom.errors import InvalidDicomError

from django.conf import settings


class DicomValidationError(ValueError):
    pass


class PatientIdMismatch(DicomValidationError):
    """The file's Patient ID belongs to someone else; the radiologist may choose to relink it."""

    def __init__(self, dicom_patient_id):
        self.dicom_patient_id = dicom_patient_id
        super().__init__(
            f"The DICOM Patient ID ({dicom_patient_id}) does not match the selected LiverLink patient."
        )


def relink_to_patient(file_bytes, patient):
    """Rewrite the file's Patient ID to the patient's MRN; returns (new bytes, old Patient ID)."""
    try:
        ds = dcmread(io.BytesIO(file_bytes))
    except (InvalidDicomError, EOFError, OSError) as exc:
        raise DicomValidationError("The uploaded file is not a readable DICOM dataset.") from exc
    original = text(ds, "PatientID")
    ds.PatientID = patient.mrn
    output = io.BytesIO()
    ds.save_as(output)
    return output.getvalue(), original


def text(ds, keyword, default=""):
    value = getattr(ds, keyword, default)
    if value is None:
        return default
    text_value = str(value).strip()
    return text_value[:255] if keyword not in ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID") else text_value[:64]


def parse_dicom(upload, patient):
    try:
        upload.seek(0)
        ds = dcmread(upload, stop_before_pixels=False)
    except (InvalidDicomError, EOFError, OSError) as exc:
        raise DicomValidationError("The uploaded file is not a readable DICOM dataset.") from exc

    if not getattr(ds, "SOPInstanceUID", ""):
        raise DicomValidationError("The DICOM file has no SOP Instance UID.")

    dicom_patient_id = text(ds, "PatientID")
    if patient is not None and dicom_patient_id and dicom_patient_id not in {patient.mrn, str(patient.pk)}:
        raise PatientIdMismatch(dicom_patient_id)

    multi = ds.get("PixelData")
    if multi is None:
        raise DicomValidationError("The DICOM object contains no pixel data.")

    metadata = {
        "study_instance_uid": text(ds, "StudyInstanceUID"),
        "series_instance_uid": text(ds, "SeriesInstanceUID"),
        "sop_instance_uid": text(ds, "SOPInstanceUID"),
        "study_description": text(ds, "StudyDescription"),
        "series_description": text(ds, "SeriesDescription"),
        "study_date": text(ds, "StudyDate"),
        "modality": text(ds, "Modality"),
        "instance_number": text(ds, "InstanceNumber"),
        "rows": int(getattr(ds, "Rows", 0) or 0) or None,
        "columns": int(getattr(ds, "Columns", 0) or 0) or None,
        "pixel_spacing": str(getattr(ds, "PixelSpacing", "")),
        "image_orientation_patient": str(getattr(ds, "ImageOrientationPatient", "")),
        "image_position_patient": str(getattr(ds, "ImagePositionPatient", "")),
        "transfer_syntax_uid": str(getattr(ds.file_meta, "TransferSyntaxUID", "")),
    }
    return ds, metadata


def preview_png(ds, **enhance_options):
    """Render one slice to PNG. enhance_options: center, width, filter_name, strength, invert."""
    from .enhance import EnhancementError, render

    try:
        pixels = render(ds, **enhance_options)
    except EnhancementError as exc:
        raise DicomValidationError(str(exc)) from exc

    output = io.BytesIO()
    Image.fromarray(pixels, mode="L").save(output, format="PNG")
    return output.getvalue()


def orthanc_upload(file_bytes):
    if not getattr(settings, "ORTHANC_URL", ""):
        return None, None

    auth = None
    username = getattr(settings, "ORTHANC_USERNAME", "")
    password = getattr(settings, "ORTHANC_PASSWORD", "")
    if username:
        import base64
        auth = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()

    request = Request(
        settings.ORTHANC_URL + "/instances",
        data=file_bytes,
        method="POST",
        headers={"Content-Type": "application/dicom", **({"Authorization": auth} if auth else {})},
    )
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise DicomValidationError("Orthanc is unavailable or rejected the DICOM instance.") from exc

    return payload.get("StudyID", ""), payload.get("ID", "")

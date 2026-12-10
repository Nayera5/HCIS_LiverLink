"""
Load a public test CT (a folder or .zip of DICOM files, e.g. HCC_002) into one patient's imaging order,
for trying the AI and CDSS flow. Test data only: never use it for real patient scans.

The web upload refuses files whose DICOM Patient ID differs from the patient's MRN (a safety check). Public
datasets carry their own IDs, so this command writes the patient's MRN into the stored copies. Public scans are
also years old (HCC_002: 1997), and the CDSS ignores imaging older than imaging_max_age_days, so the scan dates
are set to today unless --keep-dates is given. The source files are not changed.

    python manage.py load_test_ct <patient MRN or id> <folder or .zip> [--order <imaging order id>] [--keep-dates]

The order must be acquired; its radiologist is recorded as the uploader. Without --order, the patient's
newest acquired order is used.
"""
import zipfile
from io import BytesIO
from pathlib import Path

import pydicom
from django.core.files.base import ContentFile
from django.utils import timezone
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from apps.radiology.dicom import DicomValidationError, orthanc_upload, parse_dicom
from apps.radiology.models import DicomInstance, DicomStudy, ImagingOrder
from apps.registry.models import Patient

FIELDS = ('series_instance_uid', 'series_description', 'instance_number', 'rows', 'columns', 'pixel_spacing',
          'image_orientation_patient', 'image_position_patient', 'transfer_syntax_uid', 'sop_instance_uid')
DATE_TAGS = ('StudyDate', 'SeriesDate', 'AcquisitionDate', 'ContentDate')


def dicom_files(source):
    """(name, bytes) of every file in a folder (recursively) or a .zip."""
    path = Path(source)
    if path.is_dir():
        for item in sorted(p for p in path.rglob('*') if p.is_file()):
            yield item.name, item.read_bytes()
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            for name in sorted(n for n in zf.namelist() if not n.endswith('/')):
                yield Path(name).name, zf.read(name)
    else:
        raise CommandError(f'{source} is not a folder or a .zip file.')


class Command(BaseCommand):
    help = 'Load a public test CT (folder or .zip of DICOM files) into a patient\'s acquired imaging order.'

    def add_arguments(self, parser):
        parser.add_argument('patient', help='Patient MRN or id')
        parser.add_argument('source', help='Folder or .zip of DICOM files')
        parser.add_argument('--order', type=int, help='Imaging order id (default: newest acquired order)')
        parser.add_argument('--keep-dates', action='store_true', help='Keep the original scan dates')

    def handle(self, patient, source, order=None, keep_dates=False, **options):
        today = timezone.localdate().strftime('%Y%m%d')
        found = Patient.objects.filter(Q(mrn=patient) | Q(pk=int(patient) if patient.isdigit() else None)).first()
        if found is None:
            raise CommandError(f'No patient with MRN or id {patient}.')
        orders = ImagingOrder.objects.filter(patient=found, status=ImagingOrder.Status.ACQUIRED)
        imaging_order = orders.filter(pk=order).first() if order else orders.order_by('-order_date').first()
        if imaging_order is None:
            raise CommandError('The patient needs an acquired imaging order (mark the scan as acquired first).')
        if imaging_order.acquired_by is None:
            raise CommandError(f'Imaging order {imaging_order.pk} has no radiologist recorded as acquiring it.')
        uploader = imaging_order.acquired_by.user

        loaded = skipped = 0
        study = None
        with transaction.atomic():
            for name, raw in dicom_files(source):
                try:
                    ds = pydicom.dcmread(BytesIO(raw))
                except Exception:
                    skipped += 1   # not a DICOM file (e.g. a README)
                    continue
                ds.PatientID = found.mrn
                if not keep_dates:
                    for tag in DATE_TAGS:
                        if tag in ds:
                            setattr(ds, tag, today)
                out = BytesIO()
                ds.save_as(out)
                data = out.getvalue()
                try:
                    _, meta = parse_dicom(BytesIO(data), found)
                except DicomValidationError as exc:
                    self.stderr.write(f'Skipped {name}: {exc}')
                    skipped += 1
                    continue
                if study is None or study.study_instance_uid != meta['study_instance_uid']:
                    study, _ = DicomStudy.objects.get_or_create(
                        patient=found, study_instance_uid=meta['study_instance_uid'],
                        defaults={'uploaded_by': uploader, 'imaging_order': imaging_order,
                                  'study_description': meta['study_description'], 'study_date': meta['study_date'],
                                  'modality': meta['modality']})
                if study.instances.filter(sop_instance_uid=meta['sop_instance_uid']).exists():
                    skipped += 1   # already loaded
                    continue
                _, orthanc_id = orthanc_upload(data)
                instance = DicomInstance(study=study, orthanc_instance_id=orthanc_id or '')
                instance.file.save(name if name.endswith('.dcm') else f'{name}.dcm', ContentFile(data), save=False)
                for key in FIELDS:
                    setattr(instance, key, meta[key])
                instance.save()
                loaded += 1
        if not loaded:
            raise CommandError(f'No new DICOM images loaded ({skipped} skipped).')
        self.stdout.write(self.style.SUCCESS(
            f'Loaded {loaded} images into study {study.pk} of patient {found.mrn} (order {imaging_order.pk}); '
            f'{skipped} skipped. Scan date: {study.study_date}. TEST DATA ONLY.'))

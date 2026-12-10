"""Put a stand-in AI result on a loaded CT study, for testing when the AI service is not running.

The result goes through the same save code as a real run, so the review, the report, the CDSS and its
alerts work as usual. It is clearly marked as simulated in the model version and in the warnings.

  python manage.py simulate_ai_result <patient MRN or id>
  python manage.py simulate_ai_result <MRN> --lesion 62:VII                 (one 62 mm lesion: outside Milan)
  python manage.py simulate_ai_result <MRN> --lesion 25:VI --lesion 18:II   (two small lesions: within Milan)
  python manage.py simulate_ai_result <donor MRN> --liver-volume 1500       (donor: no lesions, a donor volumetry run)

Every simulated result has Couinaud segment volumes (typical shares of the liver volume), so the donor
volumetry split can be tested too: right lobe (V-VIII) is 64 % of the liver, left lobe (II-IV) 31 %.
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.ai_analysis import services
from apps.ai_analysis.models import AIAnalysis
from apps.registry.models import Patient
from apps.radiology.models import DicomStudy

SIMULATED = 'SIMULATED result (no AI model was run)'
DEFAULT_LESIONS = ['34:VII', '12:IVa']
# Typical share of the liver volume per Couinaud segment (sums to 1).
SEGMENT_SHARES = {'I': 0.05, 'II': 0.08, 'III': 0.09, 'IV': 0.14, 'V': 0.14, 'VI': 0.15, 'VII': 0.17, 'VIII': 0.18}


def parse_lesion(text):
    diameter, _, segment = text.partition(':')
    try:
        value = Decimal(diameter)
    except ArithmeticError:
        value = None
    if value is None or not 0 < value < 400:
        raise CommandError(f'Bad --lesion "{text}": use diameter in mm, optionally ":segment", e.g. 34:VII')
    return float(value), segment.strip()


class Command(BaseCommand):
    help = 'Save a simulated AI liver analysis on a CT study (testing without the AI service).'

    def add_arguments(self, parser):
        parser.add_argument('patient', help='Patient MRN or id.')
        parser.add_argument('--study', type=int, help='Study id (default: the newest study of the patient).')
        parser.add_argument('--lesion', action='append', default=[],
                            help='Lesion as diameter_mm[:segment]; repeat for several. Default: 34:VII and 12:IVa.')
        parser.add_argument('--no-lesions', action='store_true', help='A liver without lesions.')
        parser.add_argument('--liver-volume', type=float, default=1580.0, help='Liver volume in ml.')

    def handle(self, *args, **opts):
        key = opts['patient']
        patient = Patient.objects.filter(mrn=key).first() or (
            Patient.objects.filter(pk=int(key)).first() if key.isdigit() else None)
        if patient is None:
            raise CommandError(f'No patient with MRN or id "{key}".')

        studies = DicomStudy.objects.filter(patient=patient).order_by('-created_at')
        study = studies.filter(pk=opts['study']).first() if opts['study'] else studies.first()
        if study is None:
            raise CommandError('The patient has no such DICOM study: load the CT first (load_test_ct).')
        series = sorted(services.ct_series(study), key=lambda s: -s['images'])
        if not series:
            raise CommandError(f'Study {study.pk} has no images.')

        staff = getattr(study.uploaded_by, 'staff_profile', None)
        if staff is None and study.imaging_order_id and study.imaging_order.acquired_by_id:
            staff = study.imaging_order.acquired_by
        if staff is None:
            raise CommandError('Could not find the radiologist of this study.')

        donor = patient.category == Patient.Category.DONOR
        default = [] if donor else DEFAULT_LESIONS   # a living donor's liver: no lesions unless asked for
        lesions = [] if opts['no_lesions'] else [parse_lesion(t) for t in (opts['lesion'] or default)]
        result = {
            'model_version': SIMULATED,
            'input': {'type': 'simulated'},
            'liver_volume_ml': opts['liver_volume'],
            'segment_volumes_ml': {name: round(opts['liver_volume'] * share, 1)
                                   for name, share in SEGMENT_SHARES.items()},
            'lesion_count': len(lesions),
            'warnings': [f'{SIMULATED}: for testing the review, report and CDSS only.'],
            'lesions': [{'lesion_no': n, 'longest_axial_diameter_mm': d,
                         'volume_ml': round(3.1416 / 6 * (d / 10) ** 3, 1), 'couinaud_segment': seg or None}
                        for n, (d, seg) in enumerate(lesions, start=1)],
        }

        with transaction.atomic():
            analysis = AIAnalysis.objects.create(
                study=study, series_instance_uid=series[0]['series_instance_uid'], requested_by=staff,
                analysis_type=(AIAnalysis.AnalysisType.DONOR_VOLUMETRY if donor
                               else AIAnalysis.AnalysisType.LIVER_LESION),
                ai_job_id='simulated', started_at=timezone.now())
            services.save_result(analysis, result, None)

        self.stdout.write(self.style.SUCCESS(
            f'Simulated analysis #{analysis.pk} saved on study {study.pk} ({series[0]["images"]} images) '
            f'for {patient.mrn}: {len(lesions)} lesion(s) '
            + ', '.join(f'{d:g} mm' for d, _ in lesions) + '. It now waits for radiologist review'
            + (' (then confirm the donor volumetry).' if donor else '.')))

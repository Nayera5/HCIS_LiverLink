"""
python manage.py seed_cdss          create the CDSS thresholds with their defaults (idempotent: values an
                                    admin already changed are kept)
python manage.py seed_cdss --demo   also create demo patients (first name "Demo", fixed national IDs
                                    99000000000001-4) with lab results and a transplant case, so every CDSS
                                    screen has something to show. Safe to rerun: existing demo rows are
                                    reused and their lab results are not added twice. Needs an active
                                    hepatologist (staff) to order the labs; no user accounts are created.
"""
import datetime
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Staff
from apps.cdss.engine import units
from apps.cdss.engine.registry import THRESHOLD_DEFAULTS
from apps.cdss.models import CDSSThreshold
from apps.cdss.services import runner
from apps.labs import services as lab_services
from apps.labs.models import LabOrder, LabResult, LabTest
from apps.registry.models import Patient
from apps.transplant.models import CaseDonor, TransplantCase


def seed_thresholds():
    created = 0
    for name, (default, unit, _basis) in THRESHOLD_DEFAULTS.items():
        _, was_created = CDSSThreshold.objects.get_or_create(
            rule_name=name, defaults={'value': Decimal(str(default)), 'unit': unit})
        created += was_created
    return created


# national_id -> patient fields and lab values ({LOINC: [oldest, ..., newest]}, one week apart).
DEMO_PATIENTS = {
    '99000000000001': dict(
        fields=dict(first_name='Demo', last_name='HighMeld', sex='male', date_of_birth=datetime.date(1962, 3, 4),
                    category='liver_patient', blood_group='B+', weight_kg=Decimal('78'), height_cm=Decimal('174')),
        labs={units.BILI_T: [2.1, 4.0], units.INR: [1.4, 1.8], units.CREAT: [1.2, 1.9], units.NA: [134, 130],
              units.ALB: [3.0, 2.5], units.AFP: [180, 520], units.ALT: [90, 310]}),
    '99000000000002': dict(
        fields=dict(first_name='Demo', last_name='Recipient', sex='female', date_of_birth=datetime.date(1975, 8, 9),
                    category='recipient', blood_group='O+', weight_kg=Decimal('72'), height_cm=Decimal('163')),
        labs={units.BILI_T: [1.6], units.INR: [1.3], units.CREAT: [0.9], units.NA: [137], units.ALB: [3.2],
              units.AFP: [12]}),
    '99000000000003': dict(   # ABO-incompatible with the O+ recipient
        fields=dict(first_name='Demo', last_name='DonorA', sex='male', date_of_birth=datetime.date(1994, 1, 2),
                    category='donor', blood_group='A+', weight_kg=Decimal('80'), height_cm=Decimal('180')),
        labs={}),
    '99000000000004': dict(   # above the default maximum donor age (55)
        fields=dict(first_name='Demo', last_name='DonorO', sex='female', date_of_birth=datetime.date(1966, 5, 6),
                    category='donor', blood_group='O+', weight_kg=Decimal('66'), height_cm=Decimal('165')),
        labs={}),
}


def seed_demo(hepatologist):
    now = timezone.now()
    patients = {}
    for national_id, spec in DEMO_PATIENTS.items():
        patient, created = Patient.objects.get_or_create(
            national_id=national_id, defaults={**spec['fields'], 'phone': '01000000000'})
        patients[national_id] = patient
        if created and spec['labs']:
            series = max(len(values) for values in spec['labs'].values())
            for step in range(series):
                when = now - datetime.timedelta(days=7 * (series - 1 - step))
                order = LabOrder.objects.create(patient=patient, ordered_by=hepatologist)
                for code, values in spec['labs'].items():
                    if step < len(values):
                        result = LabResult.objects.create(lab_order=order, lab_test=LabTest.objects.get(code=code))
                        lab_services.record_result(result, Decimal(str(values[step])), result_time=when)

    recipient = patients['99000000000002']
    case = TransplantCase.objects.filter(recipient=recipient).first()
    if case is None:
        case = TransplantCase.objects.create(
            recipient=recipient, referred_by=hepatologist, referral_date=now.date(),
            status=TransplantCase.Status.UNDER_EVALUATION)
    for national_id in ('99000000000003', '99000000000004'):
        CaseDonor.objects.get_or_create(case=case, donor=patients[national_id])

    # Hooks already ran for the lab results; this makes sure every demo patient has a current assessment.
    for patient in patients.values():
        runner.run_for_patient(patient.pk, 'manual')
    return patients, case


class Command(BaseCommand):
    help = 'Seed the CDSS thresholds (and, with --demo, demo patients for the CDSS screens).'

    def add_arguments(self, parser):
        parser.add_argument('--demo', action='store_true', help='Also create demo patients and a demo case.')

    def handle(self, *args, **options):
        created = seed_thresholds()
        self.stdout.write(self.style.SUCCESS(
            f'{len(THRESHOLD_DEFAULTS)} CDSS thresholds ready ({created} created).'))
        if not options['demo']:
            return
        if not LabTest.objects.filter(code=units.BILI_T).exists():
            raise CommandError('Lab tests are missing: run "python manage.py seed_lab_tests" first.')
        hepatologist = (Staff.objects.filter(job_title=Staff.JobTitle.HEPATOLOGIST, user__is_active=True)
                        .order_by('pk').first())
        if hepatologist is None:
            raise CommandError('An active hepatologist is needed to order the demo labs.')
        with transaction.atomic():
            patients, case = seed_demo(hepatologist)
        mrns = ', '.join(p.mrn for p in patients.values())
        self.stdout.write(self.style.SUCCESS(f'Demo patients ready ({mrns}); demo transplant case #{case.pk}.'))

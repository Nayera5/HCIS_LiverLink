"""
python manage.py cdss_check          re-run every current CDSS assessment once (stale / missing inputs)
python manage.py cdss_check --loop   keep running, once a day (Ctrl+C to stop)

Stands in for a Celery beat schedule while Celery is switched off.
"""
import time

from django.core.management.base import BaseCommand

from apps.cdss.services.daily import INTERVAL, rerun_all


class Command(BaseCommand):
    help = 'Re-run CDSS assessments so stale and missing inputs are detected.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true', help='Repeat once a day until stopped.')

    def handle(self, *args, loop=False, **options):
        while True:
            runs, created = rerun_all('daily')
            self.stdout.write(self.style.SUCCESS(f'{runs} assessment(s) checked, {created} new.'))
            if not loop:
                return
            try:
                time.sleep(INTERVAL.total_seconds())
            except KeyboardInterrupt:
                return

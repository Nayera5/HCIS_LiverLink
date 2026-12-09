"""
Seed the default CDSS rule thresholds (spec 4.28). The admin can change them later in the app.

Sources:
- min_grwr 0.8 %: Kiuchi T. et al., Transplantation 1999 (small-for-size graft below 0.8 %).
- min_remnant_pct 30 %: Fan S.T. et al., Arch Surg 2000 (donor safety in right-lobe donation).
- min_donor_age 18: Vancouver Forum on the live liver donor (Barr M.L. et al., Transplantation 2006).
- max_donor_age 55, max_donor_bmi 30: common center policy (spec 4.28 examples).
- meld_referral 15: AASLD/AST guideline on transplant evaluation (Martin P. et al., Hepatology 2014).
- afp_critical 1000 ng/mL: OPTN policy for liver cancer exception points.
- afp_rise 15 ng/mL: project default for "rising AFP" between the last two results (no single standard).
"""
from decimal import Decimal

from django.db import migrations

# (rule_name, value, unit)
THRESHOLDS = [
    ('min_grwr', Decimal('0.8'), '%'),
    ('min_remnant_pct', Decimal('30'), '%'),
    ('min_donor_age', Decimal('18'), 'years'),
    ('max_donor_age', Decimal('55'), 'years'),
    ('max_donor_bmi', Decimal('30'), 'kg/m2'),
    ('meld_referral', Decimal('15'), 'points'),
    ('afp_rise', Decimal('15'), 'ng/mL'),
    ('afp_critical', Decimal('1000'), 'ng/mL'),
]


def seed(apps, schema_editor):
    CDSSThreshold = apps.get_model('cdss', 'CDSSThreshold')
    for rule_name, value, unit in THRESHOLDS:
        CDSSThreshold.objects.get_or_create(rule_name=rule_name, defaults={'value': value, 'unit': unit})


def unseed(apps, schema_editor):
    CDSSThreshold = apps.get_model('cdss', 'CDSSThreshold')
    CDSSThreshold.objects.filter(rule_name__in=[t[0] for t in THRESHOLDS], updated_by__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('cdss', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]

from django.db import migrations


def move_assigned_referred_cases_to_evaluation(apps, schema_editor):
    TransplantCase = apps.get_model('transplant', 'TransplantCase')
    TransplantCase.objects.filter(
        status='referred',
        coordinator__isnull=False,
    ).update(status='under_evaluation')


class Migration(migrations.Migration):
    dependencies = [
        ('transplant', '0004_casedonor_transplant_casedonor_donor_one_case'),
    ]

    operations = [
        migrations.RunPython(
            move_assigned_referred_cases_to_evaluation,
            migrations.RunPython.noop,
        ),
    ]

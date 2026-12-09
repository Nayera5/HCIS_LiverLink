from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("radiology", "0003_dicom_study_and_instance"),
        ("accounts", "0009_auditlog_outcome"),
    ]

    operations = [
        migrations.AddField(
            model_name="imagingorder",
            name="acquired_by",
            field=models.ForeignKey(
                blank=True,
                db_column="acquired_by",
                help_text="Radiologist who acquired this imaging study.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="acquired_imaging_orders",
                to="accounts.staff",
            ),
        ),
    ]

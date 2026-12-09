from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import apps.radiology.models


class Migration(migrations.Migration):

    dependencies = [
        ('radiology', '0002_order_billing_service'),
        ('registry', '0003_consent_document'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='DicomStudy',
            fields=[
                ('study_id', models.AutoField(primary_key=True, serialize=False)),
                ('study_instance_uid', models.CharField(blank=True, max_length=64)),
                ('study_description', models.CharField(blank=True, max_length=255)),
                ('study_date', models.CharField(blank=True, max_length=16)),
                ('modality', models.CharField(blank=True, max_length=16)),
                ('orthanc_study_id', models.CharField(blank=True, max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('imaging_order', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='dicom_studies', to='radiology.imagingorder')),
                ('patient', models.ForeignKey(db_column='patient_id', on_delete=django.db.models.deletion.PROTECT, related_name='dicom_studies', to='registry.patient')),
                ('uploaded_by', models.ForeignKey(db_column='uploaded_by', on_delete=django.db.models.deletion.PROTECT, related_name='uploaded_dicom_studies', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'radiology_dicom_study',
                'ordering': ['-created_at', '-study_id'],
                'indexes': [models.Index(fields=['patient', '-created_at'], name='radiology_dstudy_patient_idx'), models.Index(fields=['study_instance_uid'], name='radiology_dstudy_uid_idx')],
            },
        ),
        migrations.CreateModel(
            name='DicomInstance',
            fields=[
                ('instance_id', models.AutoField(primary_key=True, serialize=False)),
                ('file', models.FileField(max_length=500, upload_to=apps.radiology.models.dicom_upload_path)),
                ('sop_instance_uid', models.CharField(blank=True, max_length=64)),
                ('series_instance_uid', models.CharField(blank=True, max_length=64)),
                ('series_description', models.CharField(blank=True, max_length=255)),
                ('instance_number', models.CharField(blank=True, max_length=32)),
                ('rows', models.PositiveIntegerField(blank=True, null=True)),
                ('columns', models.PositiveIntegerField(blank=True, null=True)),
                ('pixel_spacing', models.TextField(blank=True)),
                ('image_orientation_patient', models.TextField(blank=True)),
                ('image_position_patient', models.TextField(blank=True)),
                ('transfer_syntax_uid', models.CharField(blank=True, max_length=64)),
                ('orthanc_instance_id', models.CharField(blank=True, max_length=64)),
                ('uploaded_at', models.DateTimeField(auto_now_add=True)),
                ('study', models.ForeignKey(db_column='study_id', on_delete=django.db.models.deletion.CASCADE, related_name='instances', to='radiology.dicomstudy')),
            ],
            options={
                'db_table': 'radiology_dicom_instance',
                'ordering': ['instance_number', 'instance_id'],
                'indexes': [models.Index(fields=['study', 'uploaded_at'], name='radiology_dinstance_study_idx'), models.Index(fields=['sop_instance_uid'], name='radiology_dinstance_uid_idx')],
            },
        ),
    ]

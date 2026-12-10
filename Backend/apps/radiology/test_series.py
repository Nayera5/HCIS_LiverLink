"""DICOM viewer back end: series grouping, slice ordering (series.py) and the study detail / order filter API.

Kept apart from tests.py, which imports the enhancement pipeline (SimpleITK).
"""
import io
import shutil
import tempfile
from types import SimpleNamespace

import numpy as np
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from apps.billing.models import Service
from apps.registry.test_api import PatientAPITestBase

from . import series
from .models import DicomInstance, DicomStudy, ImagingOrder

AXIAL = "[1.0, 0.0, 0.0, 0.0, 1.0, 0.0]"


def fake(instance_id, z=None, number="", iop=AXIAL, x=0.0):
    """A stand-in DicomInstance with the stored text fields series.py reads."""
    return SimpleNamespace(instance_id=instance_id, instance_number=number, image_orientation_patient=iop,
                           image_position_patient="" if z is None else f"[{x}, -210.0, {z}]")


def ids(result):
    return [i.instance_id for i in result["instances"]]


class SliceOrderTests(SimpleTestCase):
    def test_orders_by_position_along_the_normal_not_by_upload_or_number(self):
        # Uploaded and numbered in a shuffled order; positions decide.
        items = [fake(1, z=-396.0, number="1"), fake(2, z=-401.0, number="10"), fake(3, z=-398.5, number="2")]
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "geometry")
        self.assertEqual(ids(result), [2, 3, 1])                      # ascending along +z (feet to head)
        self.assertEqual(result["positions"], [-401.0, -398.5, -396.0])
        self.assertAlmostEqual(result["spacing_mm"], 2.5)
        self.assertEqual(result["normal"], (0.0, 0.0, 1.0))
        self.assertEqual(result["warnings"], [])

    def test_coronal_series_is_ordered_along_its_own_normal(self):
        coronal = "[1.0, 0.0, 0.0, 0.0, 0.0, -1.0]"                   # normal = +y
        items = [SimpleNamespace(instance_id=k, instance_number="", image_orientation_patient=coronal,
                                 image_position_patient=f"[0, {y}, 0]") for k, y in ((1, 5.0), (2, -5.0), (3, 0.0))]
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "geometry")
        self.assertEqual(ids(result), [2, 3, 1])

    def test_instance_number_fallback_is_numeric_not_text(self):
        items = [fake(1, number="10"), fake(2, number="2"), fake(3, number="1")]
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "instance_number")
        self.assertEqual(ids(result), [3, 2, 1])                      # 1, 2, 10 (text order would be 1, 10, 2)
        self.assertIn("ImagePositionPatient", result["warnings"][0])
        self.assertIsNone(result["positions"])

    def test_missing_instance_numbers_go_last_in_upload_order(self):
        items = [fake(5, number=""), fake(1, number="3"), fake(4, number=""), fake(2, number="1")]
        result = series.order_slices(items)
        self.assertEqual(ids(result), [2, 1, 4, 5])
        self.assertTrue(any("no InstanceNumber" in w for w in result["warnings"]))

    def test_duplicate_positions_fall_back_and_say_why(self):
        # Two acquisitions of the same region in one series: positions repeat.
        items = [fake(1, z=0.0, number="1"), fake(2, z=2.5, number="2"),
                 fake(3, z=0.0, number="3"), fake(4, z=2.5, number="4")]
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "instance_number")
        self.assertEqual(ids(result), [1, 2, 3, 4])
        self.assertIn("share the same position", result["warnings"][0])

    def test_mixed_orientation_falls_back(self):
        items = [fake(1, z=0.0, number="2"), fake(2, z=5.0, number="1", iop="[1, 0, 0, 0, 0, -1]")]
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "instance_number")
        self.assertIn("same orientation", result["warnings"][0])

    def test_irregular_spacing_is_reported(self):
        items = [fake(k, z=z) for k, z in enumerate((0.0, 2.5, 5.0, 10.0, 12.5), start=1)]   # 7.5 missing
        result = series.order_slices(items)
        self.assertEqual(result["ordering"], "geometry")
        self.assertTrue(any("irregular" in w for w in result["warnings"]))

    def test_upload_order_when_nothing_else_is_known(self):
        result = series.order_slices([fake(3), fake(1), fake(2)])
        self.assertEqual(result["ordering"], "upload_order")
        self.assertEqual(ids(result), [1, 2, 3])
        self.assertIn("upload order", result["warnings"][0])

    def test_single_slice(self):
        self.assertEqual(series.order_slices([fake(1)])["ordering"], "upload_order")
        self.assertEqual(series.order_slices([fake(1, z=3.0)])["ordering"], "geometry")
        self.assertEqual(series.order_slices([])["instances"], [])

    def test_parse_stored_values(self):
        self.assertEqual(series.parse_numbers("[-219.000000, -210.0, -401]", 3), (-219.0, -210.0, -401.0))
        self.assertEqual(series.parse_numbers("1\\0\\0\\0\\1\\0", 6), (1.0, 0.0, 0.0, 0.0, 1.0, 0.0))
        self.assertEqual(series.parse_numbers("['1e-3', '2', '3']", 3), (0.001, 2.0, 3.0))
        self.assertIsNone(series.parse_numbers("", 3))
        self.assertIsNone(series.parse_numbers("[1, 2]", 3))
        self.assertEqual(series.parse_int(" 12 "), 12)
        self.assertEqual(series.parse_int("12.0"), 12)
        self.assertIsNone(series.parse_int("abc"))
        self.assertIsNone(series.parse_int(None))

    def test_transfer_syntax_support(self):
        self.assertEqual(series.transfer_syntax_problem("1.2.840.10008.1.2.1"), "")
        self.assertEqual(series.transfer_syntax_problem(""), "")
        self.assertIn("not supported", series.transfer_syntax_problem("1.2.840.10008.1.2.4.50"))


def vfake(instance_id, z, *, x=0.0, rows=512, columns=512, spacing="[0.820312, 0.820312]", iop=AXIAL):
    """A stand-in DicomInstance with the fields volume_eligibility reads."""
    return SimpleNamespace(instance_id=instance_id, instance_number=str(instance_id), image_orientation_patient=iop,
                           image_position_patient=f"[{x}, -210.0, {z}]", rows=rows, columns=columns, pixel_spacing=spacing)


def eligibility(items, modality="CT", available=None, **kwargs):
    order = series.order_slices(items)
    present = available if available is not None else {item.instance_id: True for item in items}
    return series.volume_eligibility(order, modality=modality, available=present, **kwargs)


def stack(n, start=-390.0, step=2.5, **kwargs):
    return [vfake(k + 1, start + k * step, **kwargs) for k in range(n)]


class VolumeEligibilityTests(SimpleTestCase):
    def test_regular_ct_stack_is_eligible(self):
        # Shaped like HCC_020 series 4: 69 axial slices, 2.5 mm apart, 512 x 512, 0.82 mm pixels.
        result = eligibility(list(reversed(stack(69))))
        self.assertTrue(result["eligible"], result["reasons"])
        self.assertEqual(result["reasons"], [])
        self.assertEqual((result["slices"], result["spacing_mm"]), (69, 2.5))
        self.assertEqual(result["dimensions"], [512, 512, 69])
        self.assertEqual(result["pixel_spacing_mm"], [0.820312, 0.820312])

    def test_needs_at_least_ten_slices(self):
        self.assertTrue(eligibility(stack(10))["eligible"])
        result = eligibility(stack(9))
        self.assertFalse(result["eligible"])
        self.assertIn("at least 10 slices", " ".join(result["reasons"]))

    def test_missing_slice_makes_spacing_irregular(self):
        items = stack(12)
        del items[5]  # one slice lost: a 5 mm gap in a 2.5 mm stack
        result = eligibility(items)
        self.assertFalse(result["eligible"])
        self.assertIn("not regular", " ".join(result["reasons"]))

    def test_rounding_in_positions_is_tolerated(self):
        items = stack(12)
        items[4].image_position_patient = "[0.0, -210.0, -379.999998]"  # 4.999999-style rounding
        self.assertTrue(eligibility(items)["eligible"])

    def test_mixed_orientation_or_duplicate_positions_are_refused(self):
        mixed = stack(12)
        mixed[3].image_orientation_patient = "[1, 0, 0, 0, 0, -1]"
        self.assertIn("single orientation", " ".join(eligibility(mixed)["reasons"]))
        duplicate = stack(12)
        duplicate[7].image_position_patient = duplicate[6].image_position_patient
        self.assertFalse(eligibility(duplicate)["eligible"])

    def test_missing_geometry_is_refused(self):
        items = stack(12)
        items[0].image_position_patient = ""
        self.assertFalse(eligibility(items)["eligible"])

    def test_inconsistent_size_or_pixel_spacing_is_refused(self):
        sizes = stack(12)
        sizes[2].rows = 256
        self.assertIn("same image size", " ".join(eligibility(sizes)["reasons"]))
        pixels = stack(12)
        pixels[2].pixel_spacing = "[0.7, 0.7]"
        self.assertIn("same pixel spacing", " ".join(eligibility(pixels)["reasons"]))
        none = stack(12)
        none[2].pixel_spacing = ""
        self.assertIn("no pixel spacing", " ".join(eligibility(none)["reasons"]))

    def test_sideways_drift_is_refused(self):
        # Gantry-tilt-like stack: each slice origin moves 1 mm along x.
        tilted = [vfake(k + 1, -390.0 + k * 2.5, x=float(k)) for k in range(12)]
        result = eligibility(tilted)
        self.assertFalse(result["eligible"])
        self.assertIn("move sideways", " ".join(result["reasons"]))

    def test_missing_files_unsupported_series_and_modality(self):
        items = stack(12)
        result = eligibility(items, available={item.instance_id: True for item in items[1:]})
        self.assertIn("1 of 12 image file(s) are missing", " ".join(result["reasons"]))
        unsupported = eligibility(stack(12), supported=False, unsupported_reason="Multi-frame images (94 frames).")
        self.assertIn("Multi-frame", " ".join(unsupported["reasons"]))
        self.assertIn("CT series", " ".join(eligibility(stack(12), modality="SEG")["reasons"]))
        self.assertIn("CT series", " ".join(eligibility(stack(12), modality="")["reasons"]))


def dicom_bytes(study_uid, series_uid, z=None, number=None, series_number=None, frames=None, image_type=None):
    """A small valid CT file; geometry tags only when z is given."""
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x.dcm", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
    ds.Modality = "CT"
    ds.PatientID = "TEST"
    if number is not None:
        ds.InstanceNumber = number
    if series_number is not None:
        ds.SeriesNumber = series_number
    if image_type:
        ds.ImageType = image_type
    if z is not None:
        ds.ImagePositionPatient = [0, 0, z]
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
    count = frames or 1
    if frames:
        ds.NumberOfFrames = frames
    ds.Rows = ds.Columns = 4
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
    ds.PixelData = np.zeros(16 * count, dtype=np.uint16).tobytes()
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


class DicomStudyApiTests(PatientAPITestBase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        service = Service.objects.filter(category="imaging", is_active=True).order_by("code").first()
        self.order = ImagingOrder.objects.create(
            patient=self.own, ordered_by=self.hep.staff_profile, billing_service=service,
            clinical_indication="Viewer test", status=ImagingOrder.Status.ACQUIRED, acquired_by=self.rad.staff_profile)
        self.study_uid = generate_uid()
        self.study = DicomStudy.objects.create(patient=self.own, uploaded_by=self.rad, imaging_order=self.order,
                                               study_instance_uid=self.study_uid, study_description="CT liver",
                                               study_date="19990202", modality="CT")

    def add(self, study, series_uid, z=None, number=None, description="", syntax=ExplicitVRLittleEndian, **tags):
        item = DicomInstance(study=study, series_instance_uid=series_uid, series_description=description,
                             instance_number="" if number is None else str(number), rows=4, columns=4,
                             pixel_spacing="[0.8, 0.8]",
                             image_orientation_patient=AXIAL if z is not None else "",
                             image_position_patient=f"[0.0, 0.0, {z}]" if z is not None else "",
                             transfer_syntax_uid=syntax, sop_instance_uid=generate_uid())
        item.file.save("slice.dcm", ContentFile(dicom_bytes(study.study_instance_uid, series_uid, z, number, **tags)),
                       save=False)
        item.save()
        return item

    def detail(self, user, study=None):
        self.as_(user)
        return self.client.get(f"/api/radiology/dicom-studies/{(study or self.study).pk}/")

    def test_study_series_and_slices_in_spatial_order(self):
        volume, scout = generate_uid(), generate_uid()
        # Uploaded out of order, with numbers that sort wrongly as text.
        top = self.add(self.study, volume, z=-396.0, number=1, description="LIVER 3 PHASE", series_number=4)
        bottom = self.add(self.study, volume, z=-401.0, number=10, description="LIVER 3 PHASE", series_number=4)
        middle = self.add(self.study, volume, z=-398.5, number=2, description="LIVER 3 PHASE", series_number=4)
        self.add(self.study, scout, number=1, description="SCOUT", series_number=1, image_type=["ORIGINAL", "PRIMARY", "LOCALIZER"])

        response = self.detail(self.rad)
        self.assertEqual(response.status_code, 200, response.data)
        study = response.data["study"]
        self.assertEqual((study["study_id"], study["imaging_order"], study["patient"]["mrn"]),
                         (self.study.pk, self.order.pk, self.own.mrn))
        first, second = response.data["series"]
        self.assertEqual((first["series_instance_uid"], first["series_number"]), (scout, 1))   # by SeriesNumber
        self.assertIn("Localizer (scout) series.", first["warnings"])
        self.assertEqual(first["image_count"], 1)

        self.assertEqual((second["ordering"], second["image_count"], second["modality"]), ("geometry", 3, "CT"))
        self.assertEqual([i["instance_id"] for i in second["instances"]], [bottom.pk, middle.pk, top.pk])
        self.assertEqual([i["position_mm"] for i in second["instances"]], [-401.0, -398.5, -396.0])
        self.assertEqual(second["slice_spacing_mm"], 2.5)
        self.assertTrue(second["supported"])
        self.assertEqual(second["instances"][0]["file_url"], f"/api/radiology/dicom-instances/{bottom.pk}/download/")
        self.assertTrue(all(i["file_available"] for i in second["instances"]))

        # The file_url really serves the original file to the same user.
        self.assertEqual(self.client.get(second["instances"][0]["file_url"]).status_code, 200)

    def test_volume_eligibility_per_series_never_mixes_series(self):
        # Like HCC_020 series 4 and 5: two reconstructions of the same positions, separate series.
        recon2, recon3 = generate_uid(), generate_uid()
        ids = {recon2: [], recon3: []}
        for k in range(12):
            for uid, number in ((recon2, 4), (recon3, 5)):
                ids[uid].append(self.add(self.study, uid, z=-390.0 + k * 2.5, number=k + 1, series_number=number).pk)
        short = generate_uid()
        for k in range(5):
            self.add(self.study, short, z=k * 5.0, number=k + 1, series_number=2)
        seg = self.add(self.study, generate_uid(), number=1, frames=3, series_number=300)

        rows = {r["series_instance_uid"]: r for r in self.detail(self.rad).data["series"]}
        for uid in (recon2, recon3):
            volume = rows[uid]["volume"]
            self.assertTrue(volume["eligible"], volume["reasons"])
            self.assertEqual((volume["slices"], volume["spacing_mm"], volume["dimensions"]), (12, 2.5, [4, 4, 12]))
            # each series' volume is built only from its own slices
            self.assertEqual(sorted(i["instance_id"] for i in rows[uid]["instances"]), sorted(ids[uid]))
        self.assertFalse(rows[short]["volume"]["eligible"])
        self.assertIn("at least 10 slices", " ".join(rows[short]["volume"]["reasons"]))
        self.assertFalse(rows[seg.series_instance_uid]["volume"]["eligible"])
        self.assertIn("Multi-frame", " ".join(rows[seg.series_instance_uid]["volume"]["reasons"]))

    def test_fallback_order_without_geometry_is_numeric(self):
        uid = generate_uid()
        ten, two, one = (self.add(self.study, uid, number=n) for n in (10, 2, 1))
        row = self.detail(self.rad).data["series"][0]
        self.assertEqual(row["ordering"], "instance_number")
        self.assertEqual([i["instance_id"] for i in row["instances"]], [one.pk, two.pk, ten.pk])
        self.assertIsNone(row["instances"][0]["position_mm"])
        self.assertTrue(row["warnings"])

    def test_unsupported_multiframe_compressed_and_missing_files_are_reported(self):
        multi = self.add(self.study, generate_uid(), number=1, frames=3)
        compressed = self.add(self.study, generate_uid(), number=1, syntax="1.2.840.10008.1.2.4.50")
        partial_uid = generate_uid()
        self.add(self.study, partial_uid, z=0.0, number=1)
        lost = self.add(self.study, partial_uid, z=2.5, number=2)
        lost.file.storage.delete(lost.file.name)

        rows = {r["series_instance_uid"]: r for r in self.detail(self.hep).data["series"]}
        self.assertFalse(rows[multi.series_instance_uid]["supported"])
        self.assertIn("Multi-frame", rows[multi.series_instance_uid]["unsupported_reason"])
        self.assertEqual(rows[multi.series_instance_uid]["number_of_frames"], 3)
        self.assertFalse(rows[compressed.series_instance_uid]["supported"])
        self.assertIn("1.2.840.10008.1.2.4.50", rows[compressed.series_instance_uid]["unsupported_reason"])
        partial = rows[partial_uid]
        self.assertTrue(partial["supported"])
        self.assertIn("1 of 2 image file(s) are missing from storage.", partial["warnings"])
        self.assertEqual([i["file_available"] for i in partial["instances"]], [True, False])

    def test_access_follows_the_dicom_image_rules(self):
        self.add(self.study, generate_uid(), z=0.0, number=1)
        self.assertEqual(self.detail(self.hep).status_code, 200)           # imaging.view
        self.assertEqual(self.detail(self.pat_user).status_code, 200)      # the patient's own study
        self.assertEqual(self.detail(self.billing).status_code, 403)

        others = DicomStudy.objects.create(patient=self.other, uploaded_by=self.rad, study_instance_uid=generate_uid())
        self.assertEqual(self.detail(self.pat_user, others).status_code, 403)
        self.assertEqual(self.detail(self.rad, others).status_code, 403)   # no scan of this patient acquired
        self.as_(self.hep)
        self.assertEqual(self.client.get("/api/radiology/dicom-studies/999999/").status_code, 404)

    def test_unassigned_study_only_for_its_uploader(self):
        unassigned = DicomStudy.objects.create(patient=None, uploaded_by=self.rad, study_instance_uid=generate_uid())
        response = self.detail(self.rad, unassigned)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["study"]["patient"])
        self.assertEqual(self.detail(self.hep, unassigned).status_code, 403)

    def test_study_list_filters_by_imaging_order(self):
        loose = DicomStudy.objects.create(patient=self.own, uploaded_by=self.rad, study_instance_uid=generate_uid())
        base = f"/api/radiology/patients/{self.own.pk}/dicom-studies/"
        self.as_(self.hep)
        everything = self.client.get(base)
        self.assertEqual({s["study_id"] for s in everything.data}, {self.study.pk, loose.pk})
        self.assertEqual({s["study_id"]: s["imaging_order"] for s in everything.data},
                         {self.study.pk: self.order.pk, loose.pk: None})

        only = self.client.get(f"{base}?imaging_order={self.order.pk}")
        self.assertEqual([s["study_id"] for s in only.data], [self.study.pk])
        self.assertEqual(self.client.get(f"{base}?imaging_order=999999").data, [])
        self.assertEqual(self.client.get(f"{base}?imaging_order=abc").status_code, 400)

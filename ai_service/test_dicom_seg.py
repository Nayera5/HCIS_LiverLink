"""
Checks that the DICOM SEG lines up with the original DICOM slices (no model run needed).

A small fake CT series is written with its file names in reverse order and shuffled
InstanceNumbers. Each slice has its own off-centre rectangle, so a wrong slice order or a
flipped image shows up as a mismatch.

Run:  .venv\\Scripts\\python -m unittest -v
"""
import random
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import highdicom as hd
import numpy as np
import pydicom
import SimpleITK as sitk
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

import pipeline

SLICES, ROWS, COLS = 12, 32, 40


def fake_slice_pixels(k):
    """Air everywhere, a rectangle of soft tissue (HU 60) whose place depends on slice k."""
    hu = np.full((ROWS, COLS), -1000, np.int16)
    hu[4 + k:10 + k, 2 + 2 * k:5 + 2 * k] = 60
    return hu


def write_fake_series(folder, series=None, acquisition=None, prefix='img'):
    study, frame = '1.2.3.4', '1.2.3.5'
    series = series or generate_uid()
    numbers = list(range(1, SLICES + 1))
    random.Random(1).shuffle(numbers)  # InstanceNumber does not follow the position
    for k in range(SLICES):
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
        ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, ds.file_meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID = study, series, frame
        ds.PatientName, ds.PatientID, ds.PatientBirthDate, ds.PatientSex = 'Test^Patient', 'T1', '19700101', 'O'
        ds.StudyDate, ds.StudyTime, ds.StudyID, ds.AccessionNumber = '20260101', '120000', '1', 'A1'
        ds.ReferringPhysicianName, ds.Manufacturer = '', 'Test'
        ds.Modality, ds.SeriesNumber, ds.InstanceNumber = 'CT', 1, numbers[k]
        if acquisition:
            ds.AcquisitionNumber = acquisition
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.ImagePositionPatient = [-20.0, -16.0, -100.0 + 2.5 * k]
        ds.PixelSpacing, ds.SliceThickness = [1.0, 1.0], 2.5
        ds.Rows, ds.Columns, ds.SamplesPerPixel, ds.PhotometricInterpretation = ROWS, COLS, 1, 'MONOCHROME2'
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 1
        ds.RescaleIntercept, ds.RescaleSlope = -1024, 1
        ds.PixelData = (fake_slice_pixels(k) + 1024).astype(np.int16).tobytes()  # stored value = HU + 1024
        ds.save_as(folder / f'{prefix}_{SLICES - k:03d}.dcm', enforce_file_format=True)  # names in reverse order


def hu_from_file(path):
    ds = pydicom.dcmread(path)
    return ds.pixel_array * float(ds.RescaleSlope) + float(ds.RescaleIntercept)


class DicomSegTests(unittest.TestCase):
    def setUp(self):
        minimum = pipeline.MIN_CT_SLICES
        pipeline.MIN_CT_SLICES = 1  # the fake volumes have only a few slices
        self.addCleanup(setattr, pipeline, 'MIN_CT_SLICES', minimum)

    def test_too_few_slices_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            sitk.WriteImage(sitk.Image(8, 8, 1, sitk.sitkInt16), str(tmp / 'ct.nii.gz'))
            job = tmp / 'job'
            job.mkdir()
            pipeline.MIN_CT_SLICES = 2
            with self.assertRaisesRegex(pipeline.PipelineError, 'only 1 slice'):
                pipeline.load_ct(tmp / 'ct.nii.gz', job)

    def test_seg_frames_match_their_own_dicom_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'source'
            source.mkdir()
            write_fake_series(source)
            with zipfile.ZipFile(tmp / 'ct.zip', 'w') as zf:
                for f in source.iterdir():
                    zf.write(f, f'series/{f.name}')

            job = tmp / 'job'
            job.mkdir()
            ct_path, info, files = pipeline.load_ct(tmp / 'ct.zip', job)
            self.assertEqual(info['type'], 'dicom')
            ct = sitk.ReadImage(str(ct_path))  # the same grid the model output is on

            # stand-ins for the model output, built from the volume:
            liver = sitk.GetArrayFromImage(ct) > 0
            label_map = np.zeros(liver.shape, np.uint8)
            label_map[:4][liver[:4]] = 1  # "lesion 1" = the rectangle in the first 4 slices of the volume
            lesions = [{'lesion_no': 1}]

            pipeline.write_dicom_seg(files, ct, liver, label_map, lesions, job / 'segmentation.dcm')
            seg = hd.seg.segread(job / 'segmentation.dcm')
            self.assertEqual([s.SegmentLabel for s in seg.SegmentSequence], ['Liver', 'Lesion 1'])

            checked = 0
            for path in files:
                ds = pydicom.dcmread(path, stop_before_pixels=True)
                expected_liver = hu_from_file(path) > 0  # straight from this DICOM file
                masks = seg.get_pixels_by_source_instance(
                    [ds.SOPInstanceUID], segment_numbers=[1, 2],
                    ignore_spatial_locations=True, assert_missing_frames_are_empty=True)[0]
                np.testing.assert_array_equal(masks[..., 0] > 0, expected_liver)
                is_lesion_slice = int(round((float(ds.ImagePositionPatient[2]) + 100.0) / 2.5)) < 4
                np.testing.assert_array_equal(masks[..., 1] > 0, expected_liver & is_lesion_slice)
                checked += 1
            self.assertEqual(checked, SLICES)

    def test_couinaud_segments_follow_the_lesions_inside_the_liver(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'source'
            source.mkdir()
            write_fake_series(source)
            job = tmp / 'job'
            job.mkdir()
            with zipfile.ZipFile(tmp / 'ct.zip', 'w') as zf:
                for f in source.iterdir():
                    zf.write(f, f.name)
            ct_path, _, files = pipeline.load_ct(tmp / 'ct.zip', job)
            ct = sitk.ReadImage(str(ct_path))
            liver = sitk.GetArrayFromImage(ct) > 0
            label_map = np.zeros(liver.shape, np.uint8)
            label_map[:2][liver[:2]] = 1
            half = liver.shape[0] // 2
            seg_ii = np.zeros_like(liver)
            seg_ii[:half] = True          # spills outside the liver: must be clipped to it
            seg_vii = np.zeros_like(liver)
            seg_vii[half:] = True
            empty = np.zeros_like(liver)  # a segment the model did not find: left out

            pipeline.write_dicom_seg(files, ct, liver, label_map, [{'lesion_no': 1}], job / 'seg.dcm',
                                     {2: seg_ii, 7: seg_vii, 4: empty})
            seg = hd.seg.segread(job / 'seg.dcm')
            self.assertEqual([(s.SegmentNumber, s.SegmentLabel) for s in seg.SegmentSequence],
                             [(1, 'Liver'), (2, 'Lesion 1'), (3, 'Couinaud II'), (4, 'Couinaud VII')])
            for path in files:
                ds = pydicom.dcmread(path, stop_before_pixels=True)
                masks = seg.get_pixels_by_source_instance(
                    [ds.SOPInstanceUID], segment_numbers=[1, 3], ignore_spatial_locations=True)[0]
                np.testing.assert_array_equal(masks[..., 1] > 0, (masks[..., 1] > 0) & (masks[..., 0] > 0))

    def test_segment_masks_are_added_to_a_finished_job_without_the_other_models(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'source'
            source.mkdir()
            write_fake_series(source)
            with zipfile.ZipFile(tmp / 'ct.zip', 'w') as zf:
                for f in source.iterdir():
                    zf.write(f, f.name)
            # a finished job: its liver and lesion masks, as analyse() left them
            job = tmp / 'job'
            job.mkdir()
            ct_path, _, _ = pipeline.load_ct(tmp / 'ct.zip', job)
            ct = sitk.ReadImage(str(ct_path))
            liver = sitk.GetArrayFromImage(ct) > 0
            lesions = np.zeros(liver.shape, np.uint8)
            lesions[:2][liver[:2]] = 1
            pipeline._save_like(liver.astype(np.uint8), ct, job / 'liver.nii.gz')
            pipeline._save_like(lesions, ct, job / 'lesions.nii.gz')
            shutil.rmtree(job / 'dicom')

            tasks = []

            def fake_task(crop_path, out_dir, task, **kwargs):  # segment 2 in the upper half of the crop, 7 below
                tasks.append(task)
                crop = sitk.ReadImage(str(crop_path))
                out_dir.mkdir(parents=True)
                array = np.zeros(tuple(reversed(crop.GetSize())), np.uint8)
                half = array.shape[0] // 2
                for n, part in ((2, np.s_[:half]), (7, np.s_[half:])):
                    mask = np.zeros_like(array)
                    mask[part] = 1
                    pipeline._save_like(mask, crop, out_dir / f'liver_segment_{n}.nii.gz')

            with mock.patch.object(pipeline, 'run_task', fake_task):
                volumes = pipeline.add_segment_masks(job, tmp / 'ct.zip', [{'lesion_no': 1}])
            self.assertEqual(tasks, ['liver_segments'])  # no other model ran
            self.assertEqual(sorted(volumes), ['II', 'VII'])
            seg = hd.seg.segread(job / 'segmentation.dcm')
            self.assertEqual([s.SegmentLabel for s in seg.SegmentSequence],
                             ['Liver', 'Lesion 1', 'Couinaud II', 'Couinaud VII'])
            self.assertFalse((job / 'masks_work').exists())

    def test_two_scans_in_one_series_are_split_by_acquisition(self):
        # like HCC_002: arterial and portal phase in one series, each slice position twice
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'source'
            source.mkdir()
            write_fake_series(source, series='1.2.3.9', acquisition=1, prefix='a')
            write_fake_series(source, series='1.2.3.9', acquisition=2, prefix='b')
            with zipfile.ZipFile(tmp / 'ct.zip', 'w') as zf:
                for f in source.iterdir():
                    zf.write(f, f.name)

            job = tmp / 'job1'
            _, info, files = pipeline.load_ct(tmp / 'ct.zip', job)
            self.assertEqual(len(files), SLICES)  # one scan, not both
            self.assertEqual(info['acquisition_number'], '1')
            self.assertEqual(info['other_ct_volumes'],
                             [{'series_uid': '1.2.3.9', 'acquisition_number': '2', 'slices': SLICES}])

            job = tmp / 'job2'
            _, info, files = pipeline.load_ct(tmp / 'ct.zip', job, acquisition_number='2')
            self.assertEqual(info['acquisition_number'], '2')
            self.assertTrue(all(Path(f).name.startswith('b_') for f in files))

            with self.assertRaises(pipeline.PipelineError):
                pipeline.load_ct(tmp / 'ct.zip', tmp / 'job3', acquisition_number='7')

    def test_nifti_input_has_no_dicom_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            sitk.WriteImage(sitk.Image(8, 8, 4, sitk.sitkInt16), str(tmp / 'ct.nii.gz'))
            job = tmp / 'job'
            job.mkdir()
            _, info, files = pipeline.load_ct(tmp / 'ct.nii.gz', job)
            self.assertEqual(info['type'], 'nifti')
            self.assertIsNone(files)


if __name__ == '__main__':
    unittest.main()

"""Tests for measurements.py on synthetic masks (no model needed).

Run:  .venv\\Scripts\\python -m unittest -v
"""
import unittest

import numpy as np

import measurements

SPACING = (1.0, 1.0, 1.0)  # (z, y, x) mm


def sphere(shape, center, radius):
    z, y, x = np.ogrid[:shape[0], :shape[1], :shape[2]]
    return (z - center[0]) ** 2 + (y - center[1]) ** 2 + (x - center[2]) ** 2 <= radius ** 2


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.shape = (60, 120, 120)
        self.liver = np.zeros(self.shape, dtype=bool)
        self.liver[5:55, 10:110, 10:110] = True

    def test_volume(self):
        cube = np.zeros(self.shape, dtype=bool)
        cube[0:10, 0:10, 0:10] = True                    # 1000 mm³
        self.assertAlmostEqual(measurements.volume_ml(cube, SPACING), 1.0)
        self.assertAlmostEqual(measurements.volume_ml(cube, (2.0, 1.0, 1.0)), 2.0)

    def test_segment_volumes_are_clipped_to_the_liver(self):
        right = np.zeros(self.shape, dtype=bool)
        right[:, :, 60:] = True                           # reaches outside the liver: only the overlap counts
        left = np.zeros(self.shape, dtype=bool)
        left[5:55, 10:110, 10:60] = True
        volumes = measurements.segment_volumes_ml({5: right, 2: left}, self.liver, SPACING)
        self.assertEqual(list(volumes), ['II', 'V'])
        self.assertAlmostEqual(volumes['II'], 250.0)      # 50 x 100 x 50 voxels of 1 mm³
        self.assertAlmostEqual(volumes['V'], 250.0)
        self.assertEqual(measurements.segment_volumes_ml({}, self.liver, SPACING), {})

    def test_diameter_of_sphere(self):
        ball = sphere(self.shape, (30, 60, 60), 10)       # diameter 21 voxels (pixel centres 20 apart + 1)
        self.assertAlmostEqual(measurements.longest_axial_diameter_mm(ball, SPACING), 21.0, delta=0.5)
        # anisotropic pixels: 0.5 mm in x and y halves the diameter
        self.assertAlmostEqual(measurements.longest_axial_diameter_mm(ball, (1.0, 0.5, 0.5)), 10.5, delta=0.5)

    def test_lesions_split_sorted_and_fragments_removed(self):
        tumor = sphere(self.shape, (30, 40, 40), 6) | sphere(self.shape, (30, 80, 80), 12)
        tumor |= sphere(self.shape, (30, 40, 90), 2)       # 5 mm fragment
        lesions, label_map, removed = measurements.find_lesions(tumor, self.liver, SPACING, min_diameter_mm=10)
        self.assertEqual(len(lesions), 2)
        self.assertEqual(removed, 1)
        self.assertGreater(lesions[0]['volume_ml'], lesions[1]['volume_ml'])  # largest is lesion 1
        self.assertAlmostEqual(lesions[0]['longest_axial_diameter_mm'], 25.0, delta=0.5)
        self.assertEqual(set(np.unique(label_map)), {0, 1, 2})
        self.assertEqual(lesions[0]['slices'], [18, 42])

    def test_lesion_outside_liver_is_dropped(self):
        tumor = sphere(self.shape, (30, 60, 60), 8)
        empty_liver = np.zeros(self.shape, dtype=bool)
        lesions, _, removed = measurements.find_lesions(tumor, empty_liver, SPACING)
        self.assertEqual((lesions, removed), ([], 1))

    def test_holes_are_filled(self):
        ball = sphere(self.shape, (30, 60, 60), 10)
        hollow = ball & ~sphere(self.shape, (30, 60, 60), 4)
        lesions, _, _ = measurements.find_lesions(hollow, self.liver, SPACING)
        self.assertAlmostEqual(lesions[0]['volume_ml'], measurements.volume_ml(ball, SPACING), places=2)

    def test_couinaud_segment(self):
        lesion = sphere(self.shape, (30, 40, 40), 5)
        seg7 = np.zeros(self.shape, dtype=bool)
        seg7[:, :60, :] = True
        seg4 = ~seg7
        self.assertEqual(measurements.couinaud_segment(lesion, {7: seg7, 4: seg4}), 'VII')
        # lesion just outside both masks: found by growing
        seg_far = np.zeros(self.shape, dtype=bool)
        seg_far[:, 47:, :] = True
        self.assertEqual(measurements.couinaud_segment(lesion, {2: seg_far}), 'II')
        self.assertIsNone(measurements.couinaud_segment(lesion, {}))


if __name__ == '__main__':
    unittest.main()

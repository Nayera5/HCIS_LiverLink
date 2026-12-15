import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  comparableSeries, comparisonStudyLabel, defaultComparisonSeries, defaultComparisonStudyId, plural, sortStudiesNewestFirst,
  studyIsoDate, studySummary, studyTitle, viewerPath,
} from './dicomStudies.js'

test('a study counts its series once and every image', () => {
  const study = {
    instances: [
      { instance_id: 1, series_instance_uid: '1.2.3' },
      { instance_id: 2, series_instance_uid: '1.2.3' },
      { instance_id: 3, series_instance_uid: '1.2.4' },
      { instance_id: 4, series_instance_uid: '' },
    ],
  }
  assert.deepEqual(studySummary(study), { seriesCount: 3, imageCount: 4 })
  assert.deepEqual(studySummary({ instances: [] }), { seriesCount: 0, imageCount: 0 })
  assert.deepEqual(studySummary(undefined), { seriesCount: 0, imageCount: 0 })
})

test('title, date, viewer path and plurals', () => {
  assert.equal(studyTitle({ study_description: 'CT liver' }), 'CT liver')
  assert.equal(studyTitle({ study_description: '' }), 'DICOM study')
  assert.equal(studyIsoDate({ study_date: '19990202' }), '1999-02-02')
  assert.equal(studyIsoDate({ study_date: '' }), '')
  assert.equal(studyIsoDate({ study_date: 'garbage' }), '')
  assert.equal(viewerPath(12), '/imaging/studies/12/viewer')
  assert.equal(plural(2, 'series', 'series'), '2 series')
  assert.equal(plural(2, 'image'), '2 images')
  assert.equal(plural(1, 'image'), '1 image')
})

// --- Comparison mode
const series = (uid, extra = {}) => ({
  series_instance_uid: uid, supported: true, image_count: 2, modality: 'CT',
  instances: [{ instance_id: 1 }, { instance_id: 2 }], ...extra,
})

test('comparison studies: newest first, the default is the most recent other study', () => {
  const studies = [
    { study_id: 1, study_date: '20230101', created_at: '2023-01-02T00:00:00Z' },
    { study_id: 2, study_date: '20240601', created_at: '2024-06-02T00:00:00Z' },
    { study_id: 3, study_date: '', created_at: '2025-01-01T00:00:00Z' },
  ]
  assert.deepEqual(sortStudiesNewestFirst(studies).map((s) => s.study_id), [2, 1, 3])
  assert.equal(defaultComparisonStudyId(studies, 2), 1)
  assert.equal(defaultComparisonStudyId(studies, 1), 2)
  assert.equal(defaultComparisonStudyId([{ study_id: 7 }], 7), 7) // no other study: the current one
  assert.equal(defaultComparisonStudyId([], 7), 7)
})

test('comparison series: viewable images only, AI segmentations left out', () => {
  const list = [
    series('ct'),
    series('mr', { modality: 'MR' }),
    series('seg', { modality: 'SEG', source_series_uid: 'ct' }),
    series('bad', { supported: false }),
    series('empty', { instances: [] }),
  ]
  assert.deepEqual(comparableSeries(list).map((s) => s.series_instance_uid), ['ct', 'mr'])
})

test('comparison series default avoids the other pane when another series exists', () => {
  const list = [series('ct', { image_count: 50 }), series('mr', { modality: 'MR', image_count: 20 })]
  assert.equal(defaultComparisonSeries(list).series_instance_uid, 'ct')
  assert.equal(defaultComparisonSeries(list, 'ct').series_instance_uid, 'mr')
  assert.equal(defaultComparisonSeries([series('ct')], 'ct').series_instance_uid, 'ct') // only one: shown anyway
  assert.equal(defaultComparisonSeries([]), null)
})

test('comparison study label', () => {
  assert.equal(comparisonStudyLabel({ study_date: '20240601', modality: 'CT', study_description: 'Liver' }),
    '2024-06-01 · CT · Liver')
  assert.equal(comparisonStudyLabel({ study_date: '', modality: '', study_description: '' }), 'No date · DICOM study')
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { plural, studyIsoDate, studySummary, studyTitle, viewerPath } from './dicomStudies.js'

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

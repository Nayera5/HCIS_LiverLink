import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  clampSplit, defaultSeries, dicomDate, displayInstances, instanceAtVolumeIndex, isAxialAcquisition, isCranialFirstReversal,
  mprStatus, seriesLabel, viewModeFor, voiFromWindow,
  volumeIdFor, volumeInstances, windowFromVoi,
} from './stack.js'

const slice = (id, position, available = true) => ({ instance_id: id, position_mm: position, file_available: available })
const axial = { ordering: 'geometry', slice_normal: [0, 0, 1], instances: [slice(1, -401), slice(2, -398.5), slice(3, -396)] }

test('axial series ordered by geometry is shown cranial first', () => {
  assert.equal(isCranialFirstReversal(axial), true)
  assert.deepEqual(displayInstances(axial).map((s) => s.instance_id), [3, 2, 1])
})

test('fallback orderings and non-axial series keep the backend order', () => {
  const byNumber = { ...axial, ordering: 'instance_number' }
  assert.deepEqual(displayInstances(byNumber).map((s) => s.instance_id), [1, 2, 3])
  const coronal = { ...axial, slice_normal: [0, 1, 0] }
  assert.deepEqual(displayInstances(coronal).map((s) => s.instance_id), [1, 2, 3])
  assert.equal(isCranialFirstReversal({ ordering: 'geometry', slice_normal: null }), false)
})

test('slices whose file is missing are left out', () => {
  const series = { ...axial, instances: [slice(1, -401), slice(2, -398.5, false), slice(3, -396)] }
  assert.deepEqual(displayInstances(series).map((s) => s.instance_id), [3, 1])
  assert.deepEqual(displayInstances(undefined), [])
})

test('default series is the supported one with the most images', () => {
  const list = [
    { series_instance_uid: 'a', supported: true, image_count: 1, instances: [slice(1, 0)] },
    { series_instance_uid: 'b', supported: false, image_count: 90, instances: [slice(2, 0)] },
    { series_instance_uid: 'c', supported: true, image_count: 3, instances: [slice(3, 0), slice(4, 1), slice(5, 2)] },
    { series_instance_uid: 'd', supported: true, image_count: 5, instances: [slice(6, 0, false)] },
  ]
  assert.equal(defaultSeries(list).series_instance_uid, 'c')
  assert.equal(defaultSeries([]), null)
})

test('window <-> VOI range', () => {
  assert.deepEqual(windowFromVoi({ lower: -160, upper: 240 }), { width: 400, center: 40 })
  assert.deepEqual(voiFromWindow({ center: 40, width: 400 }), { lower: -160, upper: 240 })
  assert.equal(windowFromVoi(null), null)
})

test('labels', () => {
  assert.equal(seriesLabel({ series_number: 4, series_description: 'LIVER' }), 'Series 4 · LIVER')
  assert.equal(seriesLabel({ series_number: null, series_description: '', series_instance_uid: '1.2.3.45678901' }),
    'Series …45678901')
  assert.equal(dicomDate('19990202'), '1999-02-02')
  assert.equal(dicomDate(''), '')
})

test('MPR volume uses one series in backend spatial order, never the reversed display order', () => {
  assert.deepEqual(volumeInstances(axial).map((s) => s.instance_id), [1, 2, 3])
  assert.deepEqual(displayInstances(axial).map((s) => s.instance_id), [3, 2, 1]) // stack display stays cranial first
  const withMissing = { ...axial, instances: [slice(1, -401), slice(2, -398.5, false), slice(3, -396)] }
  assert.deepEqual(volumeInstances(withMissing).map((s) => s.instance_id), [1, 3])
  assert.deepEqual(volumeInstances(undefined), [])
})

test('series that share positions get different volume ids', () => {
  const recon2 = { series_instance_uid: '1.2.3.4' }
  const recon3 = { series_instance_uid: '1.2.3.5' }
  assert.notEqual(volumeIdFor(recon2), volumeIdFor(recon3))
  assert.equal(volumeIdFor(recon2), 'cornerstoneStreamingImageVolume:liverlink-1.2.3.4')
})

test('MPR availability follows the backend volume eligibility', () => {
  assert.deepEqual(mprStatus({ ...axial, volume: { eligible: true, reasons: [] } }), { available: true, reason: '' })
  assert.deepEqual(mprStatus({ ...axial, volume: { eligible: false, reasons: ['MPR needs at least 10 slices; this series has 3.'] } }),
    { available: false, reason: 'MPR needs at least 10 slices; this series has 3.' })
  assert.equal(mprStatus({ ...axial, volume: undefined }).available, false)
  assert.equal(mprStatus({ ...axial, instances: [], volume: { eligible: true, reasons: [] } }).available, false)
})

test('the viewer opens a volume-eligible series before a larger slice-only one', () => {
  const sliceOnly = { series_instance_uid: 'a', supported: true, image_count: 90, instances: [slice(1, 0)],
    volume: { eligible: false, reasons: ['too few'] } }
  const volume = { series_instance_uid: 'b', supported: true, image_count: 69, instances: [slice(2, 0)],
    volume: { eligible: true, reasons: [] } }
  assert.equal(defaultSeries([sliceOnly, volume]).series_instance_uid, 'b')
  assert.equal(defaultSeries([sliceOnly]).series_instance_uid, 'a')
})

test('axial acquisition and volume slice to stored instance', () => {
  assert.equal(isAxialAcquisition({ slice_normal: [0, 0, 1] }), true)
  assert.equal(isAxialAcquisition({ slice_normal: [0, -1, 0] }), false)
  assert.equal(isAxialAcquisition({ slice_normal: null }), false)
  const idOf = (item) => `wadouri:/f/${item.instance_id}`
  const volumeIds = ['wadouri:/f/3', 'wadouri:/f/2', 'wadouri:/f/1'] // the volume may keep the reverse order
  assert.equal(instanceAtVolumeIndex(axial, volumeIds, 0, idOf).instance_id, 3)
  assert.equal(instanceAtVolumeIndex(axial, volumeIds, 2, idOf).instance_id, 1)
  assert.equal(instanceAtVolumeIndex(axial, volumeIds, 9, idOf), null)
})

test('splitter fractions stay inside the grid', () => {
  assert.equal(clampSplit(0.05), 0.2)
  assert.equal(clampSplit(0.95), 0.8)
  assert.equal(clampSplit(0.42), 0.42)
  assert.equal(clampSplit(NaN), 0.5)
})

test('Stack is the default mode; MPR and volume rendering only for volume-eligible series', () => {
  const eligible = { ...axial, volume: { eligible: true, reasons: [] } }
  const sliceOnly = { ...axial, volume: { eligible: false, reasons: ['MPR needs at least 10 slices; this series has 3.'] } }
  assert.equal(viewModeFor(undefined, eligible), 'stack')
  assert.equal(viewModeFor('stack', eligible), 'stack')
  assert.equal(viewModeFor('mpr', eligible), 'mpr')
  assert.equal(viewModeFor('vr', eligible), 'vr')
  assert.equal(viewModeFor('mpr', sliceOnly), 'stack')
  assert.equal(viewModeFor('vr', sliceOnly), 'stack')
  assert.equal(viewModeFor('nonsense', eligible), 'stack')
})

// AI segmentation overlay for the workstation's 2D views (axial, sagittal, coronal).
//
// The backend reads the analysis' DICOM SEG and sends one label image per CT slice, keyed by our instance id
// (GET /api/ai/analyses/<id>/labelmap/): 1 = liver, n + 1 = lesion n, then the Couinaud segments I–VIII (newer
// runs). Each segment has a kind (liver, couinaud, lesion, other) that sets its colour; lesions are drawn on top.
// - MPR / Volume rendering: the labels are written into a labelmap volume derived from the CT volume (same grid),
//   so the overlay follows every view, slice and zoom of the workstation.
// - Stack: the label image of the shown slice is drawn on a canvas over the viewport (drawStackOverlay).
import { cache, utilities as csUtilities, volumeLoader } from '@cornerstonejs/core'
import { Enums as ToolEnums, segmentation } from '@cornerstonejs/tools'
import { getLabelmap, getSegFileLabelmap } from '../api/ai'

const LIVER_COLOR = [46, 204, 113, 255]
// One distinct colour per Couinaud segment (no pure red: red is kept for lesions).
const COUINAUD_COLORS = {
  I: [244, 162, 97, 255], II: [42, 157, 143, 255], III: [142, 202, 230, 255], IV: [255, 183, 3, 255],
  V: [131, 56, 236, 255], VI: [58, 134, 255, 255], VII: [255, 153, 200, 255], VIII: [181, 228, 140, 255],
}
// Lesions: reds and magentas, drawn over the liver and its segments.
const LESION_COLORS = [[230, 25, 45, 255], [255, 0, 140, 255], [255, 90, 20, 255], [190, 0, 60, 255], [255, 110, 110, 255]]
// Segments of other SEG files (e.g. a dataset's expert segmentation).
const OTHER_COLORS = [[241, 196, 15, 255], [155, 89, 182, 255], [52, 152, 219, 255], [230, 126, 34, 255], [26, 188, 156, 255]]
const LABELMAP = ToolEnums.SegmentationRepresentations.Labelmap
export const SEGMENT_KINDS = [
  { kind: 'liver', label: 'Liver' }, { kind: 'couinaud', label: 'Couinaud segments' },
  { kind: 'lesion', label: 'Lesions' }, { kind: 'other', label: 'Other segments' },
]

/** Kind of a segment from its label (the same rule as the backend; older backends send no kind). */
function kindOf(segment) {
  if (segment.kind) return segment.kind
  const text = segment.label.trim().toLowerCase()
  if (text === 'liver') return 'liver'
  if (text.startsWith('couinaud')) return 'couinaud'
  return /^(lesion|tumou?r)/.test(text) ? 'lesion' : 'other'
}

/**
 * The segments with their kind, colour (RGBA) and a short name ("Segment VII", "Lesion 2"); `couinaud` is the
 * roman numeral of a Couinaud segment.
 */
function describeSegments(segments) {
  const counters = { lesion: 0, other: 0 }
  return segments.map((s) => {
    const kind = kindOf(s)
    const couinaud = kind === 'couinaud' ? s.label.replace(/^couinaud\s*/i, '').trim() : null
    let color = LIVER_COLOR
    if (kind === 'couinaud') color = COUINAUD_COLORS[couinaud] || OTHER_COLORS[0]
    else if (kind === 'lesion') color = LESION_COLORS[counters.lesion++ % LESION_COLORS.length]
    else if (kind === 'other') color = OTHER_COLORS[counters.other++ % OTHER_COLORS.length]
    return { ...s, kind, couinaud, color, name: couinaud ? `Segment ${couinaud}` : s.label }
  })
}

/**
 * Colour each label value is drawn in, with the segments in `hidden` (values) left out: Map(value -> RGBA or null).
 * Each voxel holds one label, so a hidden Couinaud segment is drawn as liver (green) while the liver is shown.
 */
function shownColors({ segments }, hidden) {
  const liver = segments.find((s) => s.kind === 'liver')
  const liverShown = liver && !hidden.has(liver.value)
  return new Map(segments.map((s) => {
    if (!hidden.has(s.value)) return [s.value, s.color]
    return [s.value, s.kind === 'couinaud' && liverShown ? liver.color : null]
  }))
}

/** CSS colour of a segment (from loadSegmentation). */
export const cssColor = (segment) => `rgb(${segment.color.slice(0, 3).join(',')})`

const COUINAUD_ORDER = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII']
/**
 * An analysis' Couinaud segment volumes ({ I: mL, ... }, any order) as rows in anatomical order, with the overlay
 * colour and the share of the segments' total: [{ name, ml, percent, color }]. Empty when the run has none.
 */
export function couinaudVolumes(volumes = {}) {
  const total = Object.values(volumes || {}).reduce((sum, v) => sum + Number(v), 0)
  return COUINAUD_ORDER.filter((name) => volumes?.[name] != null).map((name) => ({
    name, ml: Number(volumes[name]), percent: total ? (Number(volumes[name]) / total) * 100 : 0,
    color: `rgb(${COUINAUD_COLORS[name].slice(0, 3).join(',')})`,
  }))
}

/** base64 of zlib-compressed bytes -> Uint8Array. */
async function inflate(base64) {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'))
  return new Uint8Array(await new Response(stream).arrayBuffer())
}

/**
 * A segmentation, decoded: { rows, columns, segments: [{ value, label, kind, couinaud, color, name }],
 * slices: Map(instance id -> Uint8Array of rows × columns labels) }.
 * `source`: { kind: 'ai', id: analysis id } or { kind: 'file', id: instance id of a stored DICOM SEG }.
 */
export async function loadSegmentation(source) {
  const labelmap = await (source.kind === 'ai' ? getLabelmap(source.id) : getSegFileLabelmap(source.id))
  const decoded = await Promise.all(labelmap.slices.map(async (s) => [s.instance_id, await inflate(s.data)]))
  return {
    rows: labelmap.rows, columns: labelmap.columns, segments: describeSegments(labelmap.segments), slices: new Map(decoded),
  }
}

const labelmapVolumeIdOf = (segmentationId) => `${segmentationId}-labelmap`

/**
 * Show `labelmap` (from loadSegmentation) on `viewportIds`. `volumeIndexOf(instanceId)` gives the slice index of a
 * stored instance in the CT volume `volumeId`, or -1. Returns the number of slices placed.
 */
export async function addAiOverlay({ volumeId, segmentationId, viewportIds, labelmap, volumeIndexOf }) {
  const volume = cache.getVolume(volumeId)
  if (!volume) throw new Error('The CT volume is not loaded.')
  const [columns, rows] = volume.dimensions
  if (columns !== labelmap.columns || rows !== labelmap.rows) {
    throw new Error(`The segmentation is ${labelmap.columns} × ${labelmap.rows}, the images ${columns} × ${rows}.`)
  }
  const labelmapVolumeId = labelmapVolumeIdOf(segmentationId)
  const labels = volumeLoader.createAndCacheDerivedLabelmapVolume(volumeId, { volumeId: labelmapVolumeId })
  const voxels = labels.voxelManager
  const sliceSize = columns * rows
  let placed = 0
  for (const [instanceId, pixels] of labelmap.slices) {
    const k = volumeIndexOf(instanceId)
    if (k < 0) continue
    const offset = k * sliceSize
    for (let i = 0; i < pixels.length; i += 1) {
      if (pixels[i]) voxels.setAtIndex(offset + i, pixels[i])
    }
    placed += 1
  }
  if (!placed) throw new Error('None of the segmented slices belong to this volume.')

  // Every segment is declared, so each one can be shown or hidden on its own (setAiOverlaySegmentsVisible).
  segmentation.addSegmentations([{
    segmentationId, representation: { type: LABELMAP, data: { volumeId: labelmapVolumeId } },
    config: { segments: Object.fromEntries(labelmap.segments.map((s) => [s.value, { label: s.name }])) },
  }])
  segmentation.addLabelmapRepresentationToViewportMap(Object.fromEntries(viewportIds.map((id) => [id, [{ segmentationId }]])))
  viewportIds.forEach((id) => labelmap.segments.forEach((s) => {
    segmentation.config.color.setSegmentIndexColor(id, segmentationId, s.value, s.color)
  }))
  segmentation.triggerSegmentationEvents.triggerSegmentationDataModified(segmentationId)
  return placed
}

export function setAiOverlayVisible(viewportIds, segmentationId, visible) {
  viewportIds.forEach((id) => {
    try {
      segmentation.config.visibility.setSegmentationRepresentationVisibility(id, { segmentationId, type: LABELMAP }, visible)
    } catch { /* the view is gone */ }
  })
}

/** Show only the segments whose value is not in `hidden` (a Set); see shownColors. */
export function setAiOverlaySegmentsVisible(viewportIds, segmentationId, labelmap, hidden) {
  const colors = shownColors(labelmap, hidden)
  viewportIds.forEach((id) => colors.forEach((color, value) => {
    try {
      if (color) segmentation.config.color.setSegmentIndexColor(id, segmentationId, value, color)
      segmentation.config.visibility.setSegmentIndexVisibility(id, { segmentationId, type: LABELMAP }, value, Boolean(color))
    } catch { /* the view is gone */ }
  }))
}

/** Remove the overlay and free its labelmap volume (safe when it was never added). */
export function removeAiOverlay(segmentationId) {
  try {
    segmentation.removeSegmentation(segmentationId)
  } catch { /* never added */ }
  try {
    cache.removeVolumeLoadObject(labelmapVolumeIdOf(segmentationId))
  } catch { /* never cached */ }
}

/** The RGBA image of one slice's labels (transparent where 0 or hidden), cached per label array. */
const sliceImages = new WeakMap()
function sliceCanvas(pixels, labelmap, alpha, hidden) {
  const { columns, rows } = labelmap
  const key = `${alpha}|${[...hidden].join(',')}`
  const cached = sliceImages.get(pixels)
  if (cached?.key === key && cached.labelmap === labelmap) return cached.canvas
  const colors = shownColors(labelmap, hidden)
  const canvas = Object.assign(document.createElement('canvas'), { width: columns, height: rows })
  const context = canvas.getContext('2d')
  const image = context.createImageData(columns, rows)
  const a = Math.round(alpha * 255)
  for (let i = 0; i < pixels.length; i += 1) {
    const color = pixels[i] && colors.get(pixels[i])
    if (!color) continue
    image.data.set([color[0], color[1], color[2], a], i * 4)
  }
  context.putImageData(image, 0, 0)
  sliceImages.set(pixels, { canvas, key, labelmap })
  return canvas
}

/**
 * Stack mode: draw the labels of the shown slice on `canvas` (laid over the viewport element), following the
 * viewport's pan, zoom, rotation and flips. `pixels`: the slice's labels, or null to clear. `labelmap`: from
 * loadSegmentation (size and colours); `hidden`: the segment values not to draw.
 */
export function drawStackOverlay(canvas, viewport, pixels, labelmap, hidden = new Set(), alpha = 0.4) {
  const { columns, rows } = labelmap
  const ratio = window.devicePixelRatio || 1
  const width = Math.round(canvas.clientWidth * ratio)
  const height = Math.round(canvas.clientHeight * ratio)
  if (canvas.width !== width || canvas.height !== height) Object.assign(canvas, { width, height })
  const context = canvas.getContext('2d')
  context.setTransform(1, 0, 0, 1, 0, 0)
  context.clearRect(0, 0, width, height)
  const imageId = viewport?.getCurrentImageId?.()
  if (!pixels || !imageId || pixels.length !== columns * rows) return
  let corners
  try {
    // Image coordinates (0, 0) = top-left corner of the first pixel.
    corners = [[0, 0], [columns, 0], [0, rows]]
      .map((point) => viewport.worldToCanvas(csUtilities.imageToWorldCoords(imageId, point)))
  } catch {
    return // the slice's geometry is not known yet
  }
  const [origin, right, down] = corners
  context.setTransform(
    ((right[0] - origin[0]) / columns) * ratio, ((right[1] - origin[1]) / columns) * ratio,
    ((down[0] - origin[0]) / rows) * ratio, ((down[1] - origin[1]) / rows) * ratio,
    origin[0] * ratio, origin[1] * ratio,
  )
  context.imageSmoothingEnabled = false
  context.drawImage(sliceCanvas(pixels, labelmap, alpha, hidden), 0, 0)
}

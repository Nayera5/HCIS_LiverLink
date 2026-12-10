// AI segmentation overlay for the workstation's 2D views (axial, sagittal, coronal).
//
// The backend reads the analysis' DICOM SEG and sends one label image per CT slice, keyed by our instance id
// (GET /api/ai/analyses/<id>/labelmap/): 1 = liver, n + 1 = lesion n.
// - MPR / Volume rendering: the labels are written into a labelmap volume derived from the CT volume (same grid),
//   so the overlay follows every view, slice and zoom of the workstation.
// - Stack: the label image of the shown slice is drawn on a canvas over the viewport (drawStackOverlay).
import { cache, utilities as csUtilities, volumeLoader } from '@cornerstonejs/core'
import { Enums as ToolEnums, segmentation } from '@cornerstonejs/tools'
import { getLabelmap, getSegFileLabelmap } from '../api/ai'

const LIVER_COLOR = [46, 204, 113, 255]
const LESION_COLORS = [[231, 76, 60, 255], [241, 196, 15, 255], [155, 89, 182, 255], [52, 152, 219, 255], [230, 126, 34, 255]]
const LABELMAP = ToolEnums.SegmentationRepresentations.Labelmap

/** RGBA colour of a label value: liver green, lesions red, yellow, purple… */
export function segmentColor(value) {
  return value === 1 ? LIVER_COLOR : LESION_COLORS[(value - 2) % LESION_COLORS.length]
}

/** base64 of zlib-compressed bytes -> Uint8Array. */
async function inflate(base64) {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'))
  return new Uint8Array(await new Response(stream).arrayBuffer())
}

/**
 * A segmentation, decoded: { rows, columns, segments: [{ value, label }],
 * slices: Map(instance id -> Uint8Array of rows × columns labels) }.
 * `source`: { kind: 'ai', id: analysis id } or { kind: 'file', id: instance id of a stored DICOM SEG }.
 */
export async function loadSegmentation(source) {
  const labelmap = await (source.kind === 'ai' ? getLabelmap(source.id) : getSegFileLabelmap(source.id))
  const decoded = await Promise.all(labelmap.slices.map(async (s) => [s.instance_id, await inflate(s.data)]))
  return { rows: labelmap.rows, columns: labelmap.columns, segments: labelmap.segments, slices: new Map(decoded) }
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

  segmentation.addSegmentations([{ segmentationId, representation: { type: LABELMAP, data: { volumeId: labelmapVolumeId } } }])
  segmentation.addLabelmapRepresentationToViewportMap(Object.fromEntries(viewportIds.map((id) => [id, [{ segmentationId }]])))
  viewportIds.forEach((id) => labelmap.segments.forEach((s) => {
    segmentation.config.color.setSegmentIndexColor(id, segmentationId, s.value, segmentColor(s.value))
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

/** Remove the overlay and free its labelmap volume (safe when it was never added). */
export function removeAiOverlay(segmentationId) {
  try {
    segmentation.removeSegmentation(segmentationId)
  } catch { /* never added */ }
  try {
    cache.removeVolumeLoadObject(labelmapVolumeIdOf(segmentationId))
  } catch { /* never cached */ }
}

/** The RGBA image of one slice's labels (transparent where 0), cached per label array. */
const sliceImages = new WeakMap()
function sliceCanvas(pixels, columns, rows, alpha) {
  const cached = sliceImages.get(pixels)
  if (cached?.alpha === alpha) return cached.canvas
  const canvas = Object.assign(document.createElement('canvas'), { width: columns, height: rows })
  const context = canvas.getContext('2d')
  const image = context.createImageData(columns, rows)
  const a = Math.round(alpha * 255)
  for (let i = 0; i < pixels.length; i += 1) {
    if (!pixels[i]) continue
    const [r, g, b] = segmentColor(pixels[i])
    image.data.set([r, g, b, a], i * 4)
  }
  context.putImageData(image, 0, 0)
  sliceImages.set(pixels, { canvas, alpha })
  return canvas
}

/**
 * Stack mode: draw the labels of the shown slice on `canvas` (laid over the viewport element), following the
 * viewport's pan, zoom, rotation and flips. `pixels`: the slice's labels, or null to clear.
 */
export function drawStackOverlay(canvas, viewport, pixels, { columns, rows }, alpha = 0.4) {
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
  context.drawImage(sliceCanvas(pixels, columns, rows, alpha), 0, 0)
}

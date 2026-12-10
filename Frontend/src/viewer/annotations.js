// Annotation and measurement tools of the stack viewer, and what is saved of them.
//
// Saved form: each Cornerstone annotation without its cached statistics (recomputed when it is shown again) and with
// the slice as `metadata.instance_id` instead of the image id (which holds the server URL). The annotated key image is
// the viewport canvas with the SVG drawing layer painted over it.
import { utilities as coreUtilities } from '@cornerstonejs/core'
import {
  AngleTool, AnnotationTool, ArrowAnnotateTool, BidirectionalTool, CircleROITool, EllipticalROITool, LengthTool,
  PlanarFreehandROITool, ProbeTool, RectangleROITool, annotation as csAnnotation,
} from '@cornerstonejs/tools'

// Undo / redo: Cornerstone's shared history. The tools record drawing and editing; deleteAnnotations() records
// deletions, so they can be undone too.
const history = coreUtilities.HistoryMemo.DefaultHistoryMemo
export const HISTORY_EVENTS = ['CORNERSTONE_TOOLS_HISTORY_UNDO', 'CORNERSTONE_TOOLS_HISTORY_REDO']
export const canUndo = () => history.canUndo
export const canRedo = () => history.canRedo
export const undo = () => history.undo()
export const redo = () => history.redo()
/** Forget the history (another series, or a saved set opened): undo never brings back drawings of something else. */
export function clearHistory() {
  history.size = history.size // eslint-disable-line no-self-assign -- the setter empties the history
}

/** Removes annotations as one undoable step (`element`: a viewport showing them, used to navigate back on undo). */
export function deleteAnnotations(items, element) {
  if (!items.length) return
  history.startGroupRecording()
  try {
    items.forEach((item) => {
      AnnotationTool.createAnnotationMemo(element, item, { deleting: true })
      csAnnotation.state.removeAnnotation(item.annotationUID)
    })
  } finally {
    history.endGroupRecording()
  }
}

export const ANNOTATION_TOOLS = [
  { key: 'length', tool: LengthTool, label: 'Length', hint: 'Distance between two points' },
  { key: 'bidirectional', tool: BidirectionalTool, label: 'Bidirectional', hint: 'Long and short axis (lesion size)' },
  { key: 'ellipse', tool: EllipticalROITool, label: 'Ellipse ROI', hint: 'Area, mean and SD of the pixel values' },
  { key: 'rectangle', tool: RectangleROITool, label: 'Rectangle ROI', hint: 'Area, mean and SD of the pixel values' },
  { key: 'circle', tool: CircleROITool, label: 'Circle ROI', hint: 'Radius, area, mean and SD' },
  {
    key: 'freehand', tool: PlanarFreehandROITool, label: 'Freehand ROI',
    hint: 'Closed outline: area, perimeter, mean, SD, min and max · open line: its length',
  },
  { key: 'angle', tool: AngleTool, label: 'Angle', hint: 'Angle between two lines (three clicks)' },
  { key: 'probe', tool: ProbeTool, label: 'Probe', hint: 'Pixel value (HU for CT) at a point' },
  { key: 'arrow', tool: ArrowAnnotateTool, label: 'Arrow + text', hint: 'Point at a finding and label it' },
]
export const ANNOTATION_TOOL_CLASSES = ANNOTATION_TOOLS.map((t) => t.tool)
const TOOL_LABELS = Object.fromEntries(ANNOTATION_TOOLS.map((t) => [t.tool.toolName, t.label]))
export const annotationToolName = (key) => ANNOTATION_TOOLS.find((t) => t.key === key)?.tool.toolName

const num = (value, digits = 1) => (Number.isFinite(value) ? value.toFixed(digits) : '—')

/** The readable value of one annotation, e.g. "23.4 mm" or "Area 120.5 mm² · Mean 54.2 · SD 8.1 HU". */
export function describeAnnotation(item) {
  const name = item.metadata?.toolName
  const stats = Object.values(item.data?.cachedStats || {})[0] || {}
  switch (name) {
    case LengthTool.toolName:
      return `${num(stats.length)} ${stats.unit || 'mm'}`
    case BidirectionalTool.toolName:
      return `${num(stats.length)} × ${num(stats.width)} ${stats.unit || 'mm'}`
    case AngleTool.toolName:
      return `${num(stats.angle)}°`
    case ProbeTool.toolName: {
      const value = Array.isArray(stats.value) ? stats.value.map((v) => num(v, 0)).join(', ') : num(stats.value, 0)
      return `${value} ${stats.modalityUnit || ''}`.trim()
    }
    case ArrowAnnotateTool.toolName:
      return item.data?.text || '(no text)'
    case PlanarFreehandROITool.toolName: {
      // An open outline is a curved line: its length only. A closed one: area, perimeter and pixel statistics.
      if (!Number.isFinite(stats.area) && Number.isFinite(stats.length)) return `Length ${num(stats.length)} ${stats.unit || 'mm'}`
      const unit = stats.modalityUnit || ''
      const parts = [`Area ${num(stats.area)} ${stats.areaUnit || 'mm²'}`]
      if (Number.isFinite(stats.perimeter)) parts.push(`Perimeter ${num(stats.perimeter)} ${stats.unit || 'mm'}`)
      if (Number.isFinite(stats.mean)) {
        parts.push(`Mean ${num(stats.mean)}`, `SD ${num(stats.stdDev)}`, `Min ${num(stats.min, 0)} / Max ${num(stats.max, 0)}${unit ? ` ${unit}` : ''}`)
      }
      return parts.join(' · ')
    }
    default: {
      const unit = stats.modalityUnit || ''
      const parts = [`Area ${num(stats.area)} ${stats.areaUnit || 'mm²'}`]
      if (name === CircleROITool.toolName && Number.isFinite(stats.radius)) parts.unshift(`r ${num(stats.radius)} ${stats.radiusUnit || 'mm'}`)
      if (Number.isFinite(stats.mean)) parts.push(`Mean ${num(stats.mean)}`, `SD ${num(stats.stdDev)}${unit ? ` ${unit}` : ''}`)
      return parts.join(' · ')
    }
  }
}

export const toolLabel = (item) => TOOL_LABELS[item.metadata?.toolName] || item.metadata?.toolName || 'Annotation'

/** This series' annotations (any of the tools above), in drawing order. */
export function seriesAnnotations(imageIds) {
  const ids = new Set(imageIds)
  return (csAnnotation.state.getAllAnnotations() || []).filter((item) =>
    TOOL_LABELS[item.metadata?.toolName] && ids.has(item.metadata?.referencedImageId))
}

export function removeAnnotations(items) {
  items.forEach((item) => csAnnotation.state.removeAnnotation(item.annotationUID))
}

/** Plain arrays for typed arrays (points are often Float32Array), so the geometry survives JSON. */
const plain = (value) => JSON.parse(JSON.stringify(value, (key, v) => (ArrayBuffer.isView(v) ? Array.from(v) : v)))

/** The saved form of `items`; `instanceIdOf(imageId)` gives the slice's instance id. */
export function serializeAnnotations(items, instanceIdOf) {
  return items.map((item) => {
    const instanceId = instanceIdOf(item.metadata?.referencedImageId)
    if (!instanceId) return null
    const { cachedStats, ...data } = item.data || {} // eslint-disable-line no-unused-vars
    const { referencedImageId, ...metadata } = item.metadata || {} // eslint-disable-line no-unused-vars
    return plain({ metadata: { ...metadata, instance_id: instanceId }, data })
  }).filter(Boolean)
}

const PLANE_NAMES = ['Sagittal', 'Coronal', 'Axial'] // dominant axis of the view normal (patient x, y, z)

/** "Sagittal", "Coronal" or "Axial" for a view plane normal. */
export function planeName(normal) {
  const sizes = [0, 1, 2].map((k) => Math.abs(normal?.[k] || 0))
  return PLANE_NAMES[sizes.indexOf(Math.max(...sizes))]
}

/**
 * Where an annotation is, for people: its stored slice ("slice 12") when drawn in the plane the series was acquired
 * in (stack viewer, or the matching MPR view), else the MPR plane ("Sagittal view · slice 80").
 */
export function annotationPlace(item, sliceLabel, acquisitionNormal) {
  const normal = item.metadata?.viewPlaneNormal
  const inPlane = !normal || !acquisitionNormal
    || Math.abs(normal[0] * acquisitionNormal[0] + normal[1] * acquisitionNormal[1] + normal[2] * acquisitionNormal[2]) > 0.99
  if (inPlane) return sliceLabel || 'slice ?'
  const index = item.metadata?.sliceIndex
  return `${planeName(normal)} view${Number.isInteger(index) ? ` · slice ${index + 1}` : ''}`
}

/** Readable measurements for the record: [{ tool, label, text }] (label: tool and where it is). */
export function measurementSummary(items, placeOf) {
  return items.map((item) => ({
    tool: toolLabel(item),
    label: `${toolLabel(item)} (${placeOf(item)})`,
    text: describeAnnotation(item),
  }))
}

/**
 * Adds saved annotations back to the viewer and returns them; `imageIdOf(instanceId)` gives the slice's image id.
 * MPR annotations keep their plane and camera (viewPlaneNormal, cameraFocalPoint, volumeId), so they reappear in
 * the view they were drawn in.
 */
export function restoreAnnotations(saved, imageIdOf, element) {
  const added = []
  ;(saved || []).forEach((item) => {
    const { instance_id: instanceId, ...metadata } = item.metadata || {}
    const imageId = imageIdOf(instanceId)
    if (!imageId || !TOOL_LABELS[metadata.toolName]) return
    const annotation = {
      annotationUID: coreUtilities.uuidv4(),
      highlighted: false,
      invalidated: true,
      isLocked: false,
      isVisible: true,
      metadata: { ...metadata, referencedImageId: imageId },
      data: { ...item.data, cachedStats: {} },
    }
    csAnnotation.state.addAnnotation(annotation, element)
    added.push(annotation)
  })
  return added
}

/**
 * Shows an annotation in one of `viewports`: the one already displaying its plane (navigated to its slice), else
 * the first that can show it. Returns false when none can.
 */
export function navigateToAnnotation(item, viewports) {
  const reference = item.metadata
  const normal = reference?.viewPlaneNormal
  const samePlane = (viewport) => {
    const camera = viewport.getCamera?.()
    if (!normal || !camera?.viewPlaneNormal) return true
    const n = camera.viewPlaneNormal
    return Math.abs(n[0] * normal[0] + n[1] * normal[1] + n[2] * normal[2]) > 0.99
  }
  const viewable = (viewport) => {
    try {
      return viewport.isReferenceViewable?.(reference, { withNavigation: true })
    } catch {
      return false
    }
  }
  const target = viewports.find((v) => samePlane(v) && viewable(v)) || viewports.find(viewable)
  if (!target) return false
  target.setViewReference(reference)
  target.render()
  return true
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image()
    image.onload = () => resolve(image)
    image.onerror = () => reject(new Error('The annotation layer could not be drawn.'))
    image.src = url
  })
}

/** PNG of what the viewport shows now: the image with its annotations drawn on it. */
export async function captureViewport(element) {
  const canvas = element?.querySelector('canvas.cornerstone-canvas')
  if (!canvas || !canvas.width || !canvas.height) throw new Error('The image is not displayed yet.')
  const out = document.createElement('canvas')
  out.width = canvas.width
  out.height = canvas.height
  const context = out.getContext('2d')
  context.fillStyle = '#000'
  context.fillRect(0, 0, out.width, out.height)
  context.drawImage(canvas, 0, 0)

  const svg = element.querySelector('svg.svg-layer')
  if (svg && svg.childElementCount) {
    const { width, height } = svg.getBoundingClientRect()
    const copy = svg.cloneNode(true)
    copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    copy.setAttribute('width', String(width))
    copy.setAttribute('height', String(height))
    copy.removeAttribute('style')
    const markup = new XMLSerializer().serializeToString(copy)
    const image = await loadImage(`data:image/svg+xml;charset=utf-8,${encodeURIComponent(markup)}`)
    context.drawImage(image, 0, 0, out.width, out.height)
  }
  return new Promise((resolve, reject) => {
    out.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('The annotated image could not be created.'))), 'image/png')
  })
}

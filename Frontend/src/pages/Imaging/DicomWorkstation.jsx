// Four-viewport DICOM workstation for ONE series: axial | sagittal / coronal | 3D, all from the same Cornerstone3D
// volume built from that series' original DICOM files.
//
// Volume: created from the backend's spatially ordered slices of this SeriesInstanceUID only (Cornerstone keeps that
// order for WADO-URI images), and only for series the backend marked eligible (series.volume_eligibility: one
// orientation, unique regular positions, same size and pixel spacing, no sideways drift, ≥ 10 CT slices, all files).
//
// 2D views (MPR): Crosshairs = the same anatomical point in all three (drag the lines); wheel / slider = slices of that
// view (the others follow through the crosshairs); Window/Level is per view: a mouse drag changes only the view under
// the mouse, and the Image panel changes the view chosen in its dropdown (or all three with "All"); invert applies to
// all three; zoom and pan act on the view under the mouse; Reset restores all. 3D view: volume rendering of the same
// volume with CT presets; its own tools (rotate, zoom, pan). Enhancement filters (SimpleITK, server-side) work on stored
// 2D slices, so they are offered for the axial view when the series was acquired axially (it then shows stored slices).
// Annotations and measurements: the same tools and panel as the stack viewer, on the three 2D views; drawings keep
// their plane, and the annotated image is taken from the 2D view last worked in.
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import {
  Enums as CoreEnums, RenderingEngine, cache, eventTarget, setVolumesForViewports, utilities as csUtilities, volumeLoader,
} from '@cornerstonejs/core'
import {
  CrosshairsTool, Enums as ToolEnums, PanTool, StackScrollTool, ToolGroupManager, TrackballRotateTool, WindowLevelTool,
  ZoomTool, annotation as csAnnotation,
} from '@cornerstonejs/tools'
import { fetchDicomInfo, fetchDicomPreview } from '../../api/imaging'
import { addAiOverlay, removeAiOverlay, setAiOverlaySegmentsVisible, setAiOverlayVisible } from '../../viewer/aiOverlay'
import { imageIdFor, initCornerstone } from '../../viewer/cornerstone'
import AiSegmentationSection from './AiSegmentationSection'
import PanelTabs from './PanelTabs'
import { InvertIcon, PanIcon, ResetIcon, WindowLevelIcon, ZoomIcon, ZoomInIcon, ZoomOutIcon } from '../../viewer/icons'
import { ANNOTATION_TOOLS, annotationToolName, deleteAnnotations, navigateToAnnotation } from '../../viewer/annotations'
import {
  clampSplit, displayInstances, instanceAtVolumeIndex, isAxialAcquisition, seriesLabel, voiFromWindow, volumeIdFor,
  volumeInstances, windowFromVoi,
} from '../../viewer/stack'
import AnnotationPanel from './AnnotationPanel'

// One subtle light grey for every crosshair line and panel label: visible on black, not glaring.
const VIEW_COLOR = 'rgb(196, 202, 212)'
const VIEWS = [
  { key: 'axial', label: 'Axial', orientation: CoreEnums.OrientationAxis.AXIAL, color: VIEW_COLOR, area: 'ax' },
  { key: 'sagittal', label: 'Sagittal', orientation: CoreEnums.OrientationAxis.SAGITTAL, color: VIEW_COLOR, area: 'sa' },
  { key: 'coronal', label: 'Coronal', orientation: CoreEnums.OrientationAxis.CORONAL, color: VIEW_COLOR, area: 'co' },
]
const VIEW_3D = { key: 'volume3d', label: '3D', color: VIEW_COLOR, area: 'vr' }
const PRESETS_3D = [
  ['CT-Bone', 'Bone'], ['CT-Soft-Tissue', 'Soft tissue'], ['CT-Liver-Vasculature', 'Liver vasculature'],
  ['CT-Chest-Contrast-Enhanced', 'Contrast enhanced'], ['CT-Muscle', 'Muscle'], ['CT-Lung', 'Lung'], ['CT-MIP', 'MIP'],
]
// The 3D view opens with the contrast-enhanced preset; the user can still pick another one from the list.
const DEFAULT_PRESET_3D = 'CT-Chest-Contrast-Enhanced'
const TOOLS = {
  crosshairs: CrosshairsTool.toolName, wl: WindowLevelTool.toolName, pan: PanTool.toolName, zoom: ZoomTool.toolName,
}
const MODE_LABELS = { crosshairs: 'Crosshairs', wl: 'Window/Level', pan: 'Pan', zoom: 'Zoom' }
const ANNOTATION_NAMES = ANNOTATION_TOOLS.map((t) => t.tool.toolName)
const PRESET_LABELS = { liver: 'Liver', vessels: 'Vessels (CTA)', abdomen: 'Abdomen', lung: 'Lung', bone: 'Bone' }
const NO_FILTER = { filter: 'none', strength: 0.5 }
// Image panel Window/Level target: one 2D view, or all three together (panel controls only, never the mouse).
const WL_TARGETS = [...VIEWS.map((v) => ({ key: v.key, label: v.label, views: [v.key] })),
  { key: 'all', label: 'All', views: VIEWS.map((v) => v.key) }]
const FILTER_DELAY_MS = 250

function CrosshairsIcon(props) {
  return (
    <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
      strokeLinecap="round" aria-hidden="true" focusable="false" {...props}>
      <path d="M12 2v7M12 15v7M2 12h7M15 12h7" /><circle cx="12" cy="12" r="1.5" />
    </svg>
  )
}
function MaximizeIcon({ restore, ...props }) {
  return (
    <svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" {...props}>
      {restore ? <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /> : <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />}
    </svg>
  )
}
const MODE_ICONS = { crosshairs: CrosshairsIcon, wl: WindowLevelIcon, pan: PanIcon, zoom: ZoomIcon }

/**
 * 2D views: left button gets `mode` (a viewing tool or an annotation tool's key); middle is always Pan, right always
 * Zoom (unless already on the left). Annotation tools not on the left stay passive: drawings show and stay editable.
 */
function applyMode(toolGroup, mode) {
  const { Primary, Secondary, Auxiliary } = ToolEnums.MouseBindings
  Object.values(TOOLS).concat(ANNOTATION_NAMES).forEach((name) => toolGroup.setToolPassive(name, { removeAllBindings: true }))
  const bindings = { [TOOLS.crosshairs]: [], [TOOLS.wl]: [], [TOOLS.pan]: [{ mouseButton: Auxiliary }], [TOOLS.zoom]: [{ mouseButton: Secondary }] }
  const primary = TOOLS[mode] || annotationToolName(mode) || TOOLS.crosshairs
  bindings[primary] = [...(bindings[primary] || []), { mouseButton: Primary }]
  Object.entries(bindings).forEach(([name, list]) => list.length && toolGroup.setToolActive(name, { bindings: list }))
}

/**
 * `show3d`: Volume Rendering mode (axial, sagittal, coronal + 3D); false = MPR mode (the three 2D views only).
 * The component stays mounted when the mode changes, so the volume is built once per series.
 */
// `active`: the workstation is on screen (false while the stack viewer is shown instead).
// `ai` (from useAiSegmentation), `aiVisible` and `onToggleAi`: the AI segmentation overlay, shared with Stack mode.
export default function DicomWorkstation({
  series, study = null, show3d = true, active = true, toolbarStart = null,
  ai = null, aiVisible = true, onToggleAi = () => {},
}) {
  const uid = useId().replace(/:/g, '')
  const engineId = `liverlink-ws-${uid}`
  const toolGroupId = `liverlink-ws-2d-${uid}`
  const toolGroup3dId = `liverlink-ws-3d-${uid}`
  const viewportId = useCallback((key) => `${engineId}-${key}`, [engineId])
  const volumeId = volumeIdFor(series)
  const elements = useRef({})
  const gridRef = useRef(null)
  const engineRef = useRef(null)
  const toolGroupRef = useRef(null)
  const defaultVoiRef = useRef(null)

  const [phase, setPhase] = useState({ state: 'starting', error: '' })
  const [threeD, setThreeD] = useState({ state: 'idle', error: '' })
  const [preset3d, setPreset3d] = useState(DEFAULT_PRESET_3D)
  const [progress, setProgress] = useState({ done: 0, total: volumeInstances(series).length })
  const [slices, setSlices] = useState({})
  const [axialInstanceId, setAxialInstanceId] = useState(null)
  const [mode, setMode] = useState('crosshairs')
  // Window/Level of each 2D view ({ axial, sagittal, coronal }); the Image panel edits the dropdown's target.
  const [wins, setWins] = useState({})
  const [wlTarget, setWlTarget] = useState('axial')
  const [invert, setInvert] = useState(false)
  const [info, setInfo] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [maximized, setMaximized] = useState(null)
  const [split, setSplit] = useState({ col: 0.5, row: 0.5 })
  const [panelOpen, setPanelOpen] = useState(true)
  const [enhance, setEnhance] = useState(NO_FILTER)
  const [filtered, setFiltered] = useState({ key: '', url: '' })
  const [filtering, setFiltering] = useState(false)
  const [overlay, setOverlay] = useState({ state: 'none', error: '' }) // the AI overlay on the 2D views
  const segmentationId = `liverlink-ai-${uid}`
  // The 2D view last worked in: its image is saved with an annotation.
  const [annotView, setAnnotView] = useState('axial')

  const ready = phase.state === 'ready'
  // Slices for the annotation panel: the same image ids and labels as the stack viewer.
  const panelSlices = useMemo(() => displayInstances(series).map((item, k) => ({
    imageId: imageIdFor(item.file_url), instanceId: item.instance_id, label: `slice ${k + 1}`,
  })), [series])
  const views2d = () => VIEWS.map((v) => engineRef.current?.getViewport(viewportId(v.key))).filter(Boolean)

  const syncWindow = useCallback(() => {
    const next = {}
    VIEWS.forEach((v) => {
      const voi = engineRef.current?.getViewport(viewportId(v.key))?.getProperties?.(volumeId)?.voiRange
      if (voi) next[v.key] = windowFromVoi(voi)
    })
    setWins(next)
  }, [viewportId, volumeId])

  const syncSlices = useCallback(() => {
    const next = {}
    VIEWS.forEach((v) => {
      const viewport = engineRef.current?.getViewport(viewportId(v.key))
      if (!viewport?.getNumberOfSlices) return
      next[v.key] = { index: viewport.getSliceIndex(), count: viewport.getNumberOfSlices(), instanceId: null }
      // The stored slice it shows, when the view is in the plane the series was acquired in.
      const normal = viewport.getCamera?.()?.viewPlaneNormal
      const acquired = series.slice_normal
      const imageIdsOfVolume = cache.getVolume(volumeId)?.imageIds
      if (normal && acquired && imageIdsOfVolume && viewport.getCurrentImageIdIndex
        && Math.abs(normal[0] * acquired[0] + normal[1] * acquired[1] + normal[2] * acquired[2]) > 0.99) {
        next[v.key].instanceId = instanceAtVolumeIndex(series, imageIdsOfVolume, viewport.getCurrentImageIdIndex(volumeId),
          (item) => imageIdFor(item.file_url))?.instance_id ?? null
      }
    })
    setSlices(next)
    // The stored slice shown in the axial view (for the server-side enhancement of that slice).
    const axialView = engineRef.current?.getViewport(viewportId('axial'))
    const imageIds = cache.getVolume(volumeId)?.imageIds
    if (axialView?.getCurrentImageIdIndex && imageIds) {
      const instance = instanceAtVolumeIndex(series, imageIds, axialView.getCurrentImageIdIndex(volumeId),
        (item) => imageIdFor(item.file_url))
      setAxialInstanceId(instance?.instance_id ?? null)
    }
  }, [viewportId, volumeId, series])

  // --- Engine, 3 orthographic views, tools and the volume (once per mount; the 3D view is added
  //     lazily below, the first time Volume Rendering mode is shown).
  useEffect(() => {
    let cancelled = false
    let engine = null
    const ids2d = VIEWS.map((v) => viewportId(v.key))
    const colorOf = Object.fromEntries(VIEWS.map((v) => [viewportId(v.key), v.color]))
    initCornerstone()
      .then(async () => {
        if (cancelled) return
        engine = new RenderingEngine(engineId)
        VIEWS.forEach((v) => engine.enableElement({
          viewportId: viewportId(v.key), type: CoreEnums.ViewportType.ORTHOGRAPHIC, element: elements.current[v.key],
          defaultOptions: { orientation: v.orientation, background: [0, 0, 0] },
        }))
        engineRef.current = engine

        const toolGroup = ToolGroupManager.createToolGroup(toolGroupId)
        ;[TOOLS.wl, TOOLS.pan, TOOLS.zoom, StackScrollTool.toolName, ...ANNOTATION_NAMES].forEach((name) => toolGroup.addTool(name))
        toolGroup.addTool(TOOLS.crosshairs, {
          getReferenceLineColor: (id) => colorOf[id] || VIEW_COLOR,
          getReferenceLineControllable: () => true,
          getReferenceLineDraggableRotatable: () => false, // orthogonal planes only (no oblique MPR yet)
          getReferenceLineSlabThicknessControlsOn: () => false,
        })
        ids2d.forEach((id) => toolGroup.addViewport(id, engineId))
        toolGroup.setToolActive(StackScrollTool.toolName, { bindings: [{ mouseButton: ToolEnums.MouseBindings.Wheel }] })
        toolGroupRef.current = toolGroup
        // No W/L synchroniser: each 2D view has its own volume actor, so Window/Level stays per view.

        // One volume from this series' slices only, in the backend's spatial order.
        const imageIds = volumeInstances(series).map((item) => imageIdFor(item.file_url))
        setPhase({ state: 'loading', error: '' })
        const volume = await volumeLoader.createAndCacheVolume(volumeId, { imageIds })
        if (cancelled) return
        volume.load()
        await setVolumesForViewports(engine, [{ volumeId }], ids2d)
        if (cancelled) return
        applyMode(toolGroup, 'crosshairs')
        engine.render()
        defaultVoiRef.current = engine.getViewport(ids2d[0])?.getProperties?.(volumeId)?.voiRange || null
        setPhase({ state: 'ready', error: '' })
      })
      .catch((error) => {
        if (cancelled) return
        setPhase({ state: 'error', error: `The volume could not be created: ${error?.message || error}` })
        setThreeD({ state: 'error', error: 'No volume: 3D rendering is not available.' })
      })
    return () => {
      cancelled = true
      ToolGroupManager.destroyToolGroup(toolGroupId)
      if (ToolGroupManager.getToolGroup(toolGroup3dId)) ToolGroupManager.destroyToolGroup(toolGroup3dId)
      engine?.destroy()
      engineRef.current = null
      toolGroupRef.current = null
    }
  }, [engineId, toolGroupId, toolGroup3dId, viewportId, volumeId, series])

  // --- 3D view: added to the same engine and volume the first time Volume Rendering mode is shown, then kept, so
  //     switching between MPR and Volume Rendering never rebuilds the volume. A failure leaves the 2D views working.
  const threeDStarted = useRef(false)
  const preset3dRef = useRef(preset3d)
  useEffect(() => { preset3dRef.current = preset3d }, [preset3d])
  const want3d = ready && show3d
  useEffect(() => {
    const engine = engineRef.current
    if (!want3d || !engine || threeDStarted.current) return
    threeDStarted.current = true
    const id3d = viewportId(VIEW_3D.key)
    Promise.resolve()
      .then(async () => {
        engine.enableElement({
          viewportId: id3d, type: CoreEnums.ViewportType.VOLUME_3D, element: elements.current[VIEW_3D.key],
          defaultOptions: { orientation: CoreEnums.OrientationAxis.CORONAL, background: [0, 0, 0] },
        })
        const toolGroup3d = ToolGroupManager.createToolGroup(toolGroup3dId)
        ;[TrackballRotateTool.toolName, TOOLS.zoom, TOOLS.pan].forEach((name) => toolGroup3d.addTool(name))
        toolGroup3d.addViewport(id3d, engineId)
        const { Primary, Secondary, Auxiliary } = ToolEnums.MouseBindings
        toolGroup3d.setToolActive(TrackballRotateTool.toolName, { bindings: [{ mouseButton: Primary }] })
        toolGroup3d.setToolActive(TOOLS.zoom, { bindings: [{ mouseButton: Secondary }] })
        toolGroup3d.setToolActive(TOOLS.pan, { bindings: [{ mouseButton: Auxiliary }] })
        await setVolumesForViewports(engine, [{ volumeId }], [id3d])
        if (engineRef.current !== engine) return // left this series meanwhile
        const viewport3d = engine.getViewport(id3d)
        viewport3d.setProperties({ preset: preset3dRef.current })
        viewport3d.render()
        setThreeD({ state: 'ready', error: '' })
      })
      .catch((error) => {
        if (engineRef.current === engine) {
          setThreeD({ state: 'error', error: `3D volume rendering could not start: ${error?.message || error}` })
        }
      })
  }, [want3d, viewportId, toolGroup3dId, engineId, volumeId])

  // --- AI segmentation overlay: the series' AI segmentation (loaded by the page) on the three 2D views.
  const labelmap = ai?.state === 'ready' ? ai.labelmap : null
  useEffect(() => {
    if (!ready || !labelmap) return undefined
    let active = true
    const ids2d = VIEWS.map((v) => viewportId(v.key))
    const imageIds = cache.getVolume(volumeId)?.imageIds || []
    const indexOf = new Map(volumeInstances(series).map((item) => [item.instance_id, imageIds.indexOf(imageIdFor(item.file_url))]))
    addAiOverlay({ volumeId, segmentationId, viewportIds: ids2d, labelmap, volumeIndexOf: (id) => indexOf.get(id) ?? -1 })
      .then(() => {
        if (!active) return
        engineRef.current?.render()
        setOverlay({ state: 'ready', error: '' })
      })
      .catch((error) => active && setOverlay({ state: 'error', error: error?.message || 'The AI segmentation could not be shown.' }))
    return () => {
      active = false
      setOverlay({ state: 'none', error: '' })
      removeAiOverlay(segmentationId)
    }
  }, [ready, labelmap, series, volumeId, viewportId, segmentationId])

  const aiHidden = ai?.hidden
  useEffect(() => {
    if (overlay.state !== 'ready') return
    const ids2d = VIEWS.map((v) => viewportId(v.key))
    setAiOverlayVisible(ids2d, segmentationId, aiVisible)
    if (labelmap && aiHidden) setAiOverlaySegmentsVisible(ids2d, segmentationId, labelmap, aiHidden)
    engineRef.current?.render()
  }, [overlay.state, aiVisible, aiHidden, labelmap, viewportId, segmentationId])
  const aiShown = overlay.state === 'error' ? { ...ai, state: 'error', error: overlay.error } : ai

  // --- Volume streaming progress and load errors.
  useEffect(() => {
    const onModified = (event) => {
      const detail = event.detail || {}
      if (detail.volumeId === volumeId) setProgress({ done: detail.framesProcessed ?? 0, total: detail.numberOfFrames ?? 0 })
    }
    const onCompleted = (event) => {
      if (event.detail?.volumeId === volumeId) setProgress((p) => ({ ...p, done: p.total }))
    }
    const onLoadError = (event) => {
      const imageId = event.detail?.imageId || ''
      if (volumeInstances(series).some((item) => imageId.endsWith(item.file_url))) {
        setLoadError('Some slices could not be loaded; the volume may be incomplete.')
      }
    }
    eventTarget.addEventListener(CoreEnums.Events.IMAGE_VOLUME_MODIFIED, onModified)
    eventTarget.addEventListener(CoreEnums.Events.IMAGE_VOLUME_LOADING_COMPLETED, onCompleted)
    eventTarget.addEventListener(CoreEnums.Events.IMAGE_LOAD_ERROR, onLoadError)
    return () => {
      eventTarget.removeEventListener(CoreEnums.Events.IMAGE_VOLUME_MODIFIED, onModified)
      eventTarget.removeEventListener(CoreEnums.Events.IMAGE_VOLUME_LOADING_COMPLETED, onCompleted)
      eventTarget.removeEventListener(CoreEnums.Events.IMAGE_LOAD_ERROR, onLoadError)
    }
  }, [volumeId, series])

  // --- Slice positions and per-view W/L of the 2D views (mouse, wheel, crosshairs, panel).
  useEffect(() => {
    if (!ready) return undefined
    const nodes = VIEWS.map((v) => elements.current[v.key]).filter(Boolean)
    const events = [CoreEnums.Events.VOLUME_NEW_IMAGE, CoreEnums.Events.CAMERA_MODIFIED]
    nodes.forEach((node) => {
      events.forEach((name) => node.addEventListener(name, syncSlices))
      node.addEventListener(CoreEnums.Events.VOI_MODIFIED, syncWindow)
    })
    syncSlices()
    syncWindow()
    return () => nodes.forEach((node) => {
      events.forEach((name) => node.removeEventListener(name, syncSlices))
      node.removeEventListener(CoreEnums.Events.VOI_MODIFIED, syncWindow)
    })
  }, [ready, syncSlices, syncWindow])

  // --- Keep the four views sized to their panels (window, splitters, maximize, side panels).
  useEffect(() => {
    const grid = gridRef.current
    if (!ready || !grid || typeof ResizeObserver === 'undefined') return undefined
    // Skipped while the workstation is hidden (Stack mode): it is resized again when it is shown.
    const observer = new ResizeObserver(() => {
      if (grid.clientWidth > 0 && grid.clientHeight > 0) engineRef.current?.resize(true, true)
    })
    observer.observe(grid)
    VIEWS.concat(VIEW_3D).forEach((v) => elements.current[v.key] && observer.observe(elements.current[v.key]))
    return () => observer.disconnect()
  }, [ready])

  // --- Left-button tool of the 2D views.
  useEffect(() => {
    if (ready && toolGroupRef.current) applyMode(toolGroupRef.current, mode)
  }, [ready, mode])

  // --- Presets and pixel range: the same /info/ endpoint as the stack viewer.
  const firstInstanceId = volumeInstances(series)[0]?.instance_id
  useEffect(() => {
    if (!firstInstanceId) return undefined
    let active = true
    fetchDicomInfo(firstInstanceId).then((data) => active && setInfo(data)).catch(() => active && setInfo(null))
    return () => { active = false }
  }, [firstInstanceId])

  // --- Axial enhancement: the existing server pipeline (SimpleITK) renders the stored slice shown in the axial view
  //     with the axial view's own window / level.
  const canEnhance = isAxialAcquisition(series)
  const filterOn = canEnhance && enhance.filter !== 'none'
  const axialWin = wins.axial
  const filterKey = filterOn && axialInstanceId
    ? JSON.stringify([axialInstanceId, { wc: axialWin?.center, ww: axialWin?.width, filter: enhance.filter, strength: enhance.strength, invert }])
    : ''
  useEffect(() => {
    if (!filterKey) return undefined
    const [instanceId, request] = JSON.parse(filterKey)
    let active = true
    const timer = setTimeout(() => {
      setFiltering(true)
      fetchDicomPreview(instanceId, request)
        .then((blob) => {
          if (!active) return
          setFiltered((previous) => {
            if (previous.url) URL.revokeObjectURL(previous.url)
            return { key: filterKey, url: URL.createObjectURL(blob) }
          })
        })
        .catch((error) => active && setLoadError(error?.message || 'The enhanced slice could not be rendered.'))
        .finally(() => active && setFiltering(false))
    }, FILTER_DELAY_MS)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [filterKey])
  const filteredUrl = filterKey && filtered.key === filterKey ? filtered.url : ''
  const filteredUrlRef = useRef('')
  useEffect(() => { filteredUrlRef.current = filtered.url }, [filtered.url])
  useEffect(() => () => {
    if (filteredUrlRef.current) URL.revokeObjectURL(filteredUrlRef.current)
  }, [])

  // --- Controls.
  const render = () => engineRef.current?.render()
  const withViews = (action) => {
    if (!ready) return
    views2d().forEach(action)
    render()
  }
  // Image panel Window/Level: applies to the dropdown's target only (one view, or all three with "All"). Mouse
  // Window/Level is not affected: the WindowLevel tool always changes only the view under the mouse.
  const target = WL_TARGETS.find((t) => t.key === wlTarget) || WL_TARGETS[0]
  const targetWins = target.views.map((key) => wins[key]).filter(Boolean)
  const win = targetWins[0] || null // shown in the panel ("All": the axial view's values)
  const sameWin = (a, b) => Math.round(a.center) === Math.round(b.center) && Math.round(a.width) === Math.round(b.width)
  const mixedWin = targetWins.some((w) => !sameWin(w, win))
  const setWindow = (next) => {
    if (!ready) return
    const value = { center: next.center, width: Math.max(1, next.width) }
    target.views.forEach((key) => {
      const viewport = engineRef.current?.getViewport(viewportId(key))
      if (viewport) viewport.setProperties({ voiRange: voiFromWindow(value) }, volumeId)
    })
    render()
    setWins((current) => ({ ...current, ...Object.fromEntries(target.views.map((key) => [key, value])) }))
  }
  const applyPreset = (key) => {
    if (key === 'default') {
      if (ready && defaultVoiRef.current) {
        target.views.forEach((view) => {
          engineRef.current?.getViewport(viewportId(view))?.setProperties({ voiRange: defaultVoiRef.current }, volumeId)
        })
        render()
      }
      syncWindow()
    } else if (info?.presets?.[key]) {
      setWindow(info.presets[key])
    }
  }
  const toggleInvert = () => {
    withViews((viewport) => viewport.setProperties({ invert: !invert }, volumeId))
    setInvert(!invert)
  }
  const zoomBy = (factor) => withViews((viewport) => viewport.setZoom(viewport.getZoom() * factor))
  const recenterCrosshairs = () => toolGroupRef.current?.getToolInstance(TOOLS.crosshairs)?.computeToolCenter?.()
  const resetView = (key) => {
    const viewport = engineRef.current?.getViewport(viewportId(key))
    if (!viewport) return
    viewport.resetCamera()
    if (key !== VIEW_3D.key) recenterCrosshairs()
    viewport.render()
    syncSlices()
  }
  const resetAll = () => {
    withViews((viewport) => {
      viewport.resetCamera()
      viewport.setProperties({ invert: false, ...(defaultVoiRef.current && { voiRange: defaultVoiRef.current }) }, volumeId)
    })
    engineRef.current?.getViewport(viewportId(VIEW_3D.key))?.resetCamera()
    recenterCrosshairs()
    render()
    setInvert(false)
    setEnhance(NO_FILTER)
    syncWindow()
    syncSlices()
  }
  const goToSlice = (key, index) => {
    const element = elements.current[key]
    if (element) csUtilities.jumpToSlice(element, { imageIndex: index, volumeId }).catch(() => {})
  }
  const choosePreset3d = (preset) => {
    setPreset3d(preset)
    const viewport3d = engineRef.current?.getViewport(viewportId(VIEW_3D.key))
    if (viewport3d && threeD.state === 'ready') {
      viewport3d.setProperties({ preset })
      viewport3d.render()
    }
  }
  const toggleMaximize = (key) => setMaximized((current) => (current === key ? null : key))

  // --- Annotations: Delete removes the selected drawing; the panel jumps to a drawing's view and slice.
  const onViewKeyDown = (event) => {
    if (event.key !== 'Delete' && event.key !== 'Backspace') return
    const selected = csAnnotation.selection.getAnnotationsSelected?.() || []
    if (!selected.length) return
    deleteAnnotations(selected, event.currentTarget) // undoable
    render()
    event.preventDefault()
  }
  const goToAnnotation = (item) => {
    if (!ready) return
    navigateToAnnotation(item, views2d())
    syncSlices()
  }

  // Splitters: drag the vertical / horizontal divider to resize the columns / rows.
  const dragSplit = (axis) => (event) => {
    const grid = gridRef.current
    if (!grid) return
    event.preventDefault()
    const target = event.currentTarget
    target.setPointerCapture(event.pointerId)
    const move = (e) => {
      const rect = grid.getBoundingClientRect()
      setSplit((s) => (axis === 'col'
        ? { ...s, col: clampSplit((e.clientX - rect.left) / rect.width) }
        : { ...s, row: clampSplit((e.clientY - rect.top) / rect.height) }))
    }
    const up = () => {
      target.removeEventListener('pointermove', move)
      target.removeEventListener('pointerup', up)
      target.removeEventListener('pointercancel', up)
    }
    target.addEventListener('pointermove', move)
    target.addEventListener('pointerup', up)
    target.addEventListener('pointercancel', up)
  }
  const splitKey = (axis) => (event) => {
    const step = { ArrowLeft: -0.05, ArrowUp: -0.05, ArrowRight: 0.05, ArrowDown: 0.05 }[event.key]
    if (!step) return
    event.preventDefault()
    setSplit((s) => ({ ...s, [axis]: clampSplit(s[axis] + step) }))
  }

  const range = info ? Math.max(1, info.max_value - info.min_value) : null
  const activePreset = info && win && !mixedWin ? (
    Object.entries(info.presets || {}).find(([, w]) =>
      Math.round(w.center) === Math.round(win.center) && Math.round(w.width) === Math.round(win.width))?.[0] || 'custom'
  ) : 'custom'
  const annotating = Boolean(annotationToolName(mode))
  const annotLabel = VIEWS.find((v) => v.key === annotView)?.label || 'Axial'
  const annotSlice = slices[annotView]
  const annotInstance = annotSlice?.instanceId ? panelSlices.find((s) => s.instanceId === annotSlice.instanceId) : null
  const keyImage = annotInstance || {
    imageId: null, instanceId: null,
    label: `${annotLabel} view${annotSlice ? ` · slice ${annotSlice.index + 1}` : ''}`,
  }
  const loadingVolume = progress.total > 0 && progress.done < progress.total
  const volume = series.volume || {}
  // The 3D panel exists only in Volume Rendering mode: a maximized 3D view is ignored in MPR mode.
  const maxKey = !show3d && maximized === VIEW_3D.key ? null : maximized
  const gridStyle = maxKey ? undefined : {
    gridTemplateColumns: `${split.col}fr 6px ${1 - split.col}fr`,
    gridTemplateRows: `${split.row}fr 6px ${1 - split.row}fr`,
  }

  return (
    <div className="dv-work">
      <div className="dv-toolbar" role="toolbar" aria-label="Workstation tools">
        {toolbarStart}
        {toolbarStart && <span className="dv-toolbar__sep" aria-hidden="true" />}
        <div className="dv-toolbar__group" role="group" aria-label="Left mouse button tool (2D views)">
          {/* Crosshairs is the default left-drag tool (no button): clicking an active tool again returns to it. */}
          {Object.entries(MODE_LABELS).filter(([key]) => key !== 'crosshairs').map(([key, label]) => {
            const Icon = MODE_ICONS[key]
            return (
              <button key={key} type="button" className={`dv-tool${mode === key ? ' is-active' : ''}`} disabled={!ready}
                title={`${label} (left drag, 2D views)${mode === key ? ' · click again for crosshairs' : ''}`}
                aria-pressed={mode === key} onClick={() => setMode((current) => (current === key ? 'crosshairs' : key))}>
                <Icon /><span>{label}</span>
              </button>
            )
          })}
        </div>
        <span className="dv-toolbar__sep" aria-hidden="true" />
        <div className="dv-toolbar__group" role="group" aria-label="2D views">
          <button type="button" className="dv-tool dv-tool--icon" disabled={!ready} title="Zoom in (2D views)"
            aria-label="Zoom in" onClick={() => zoomBy(1.25)}><ZoomInIcon /></button>
          <button type="button" className="dv-tool dv-tool--icon" disabled={!ready} title="Zoom out (2D views)"
            aria-label="Zoom out" onClick={() => zoomBy(0.8)}><ZoomOutIcon /></button>
          <button type="button" className={`dv-tool dv-tool--icon${invert ? ' is-active' : ''}`} disabled={!ready}
            title="Invert (2D views)" aria-label="Invert" aria-pressed={invert} onClick={toggleInvert}><InvertIcon /></button>
          <button type="button" className="dv-tool" disabled={!ready} title="Reset all views"
            onClick={resetAll}><ResetIcon /><span>Reset all</span></button>
        </div>
        {overlay.state === 'ready' && (
          <>
            <span className="dv-toolbar__sep" aria-hidden="true" />
            <button type="button" className={`dv-tool${aiVisible ? ' is-active' : ''}`} aria-pressed={aiVisible}
              title="Show or hide the AI segmentation (liver, Couinaud segments, lesions) on the 2D views"
              onClick={onToggleAi}><span>AI overlay</span></button>
          </>
        )}
        <div className="dv-toolbar__status" aria-live="polite">
          {annotating && (
            <>
              <span className="dv-chip dv-chip--accent">Annotating · {ANNOTATION_TOOLS.find((t) => t.key === mode)?.label}</span>
              <button type="button" className="dv-link" onClick={() => setMode('crosshairs')}>Stop</button>
            </>
          )}
          {win && <span className="dv-chip" title="Window/Level target of the Image panel">
            {target.label} · {mixedWin ? 'different per view' : `W ${Math.round(win.width)} / L ${Math.round(win.center)}`}</span>}
          {loadingVolume
            ? <span className="dv-chip dv-chip--warn">Loading volume {progress.done} / {progress.total}</span>
            : ready && <span className="dv-chip">Volume · {progress.total} slices</span>}
          <button type="button" className={`dv-tool${panelOpen ? ' is-active' : ''}`} aria-pressed={panelOpen}
            title="Show or hide the image panel" onClick={() => setPanelOpen((open) => !open)}>
            <span>Image panel</span>
          </button>
        </div>
      </div>

      <div className={`dv-stage-row${panelOpen ? '' : ' is-panel-closed'}`}>
        <div ref={gridRef} className={`dv-quad${maxKey ? ' is-maximized' : ''}${show3d ? '' : ' is-mpr'}`} style={gridStyle}>
          {VIEWS.map((v) => {
            const s = slices[v.key]
            const isMax = maxKey === v.key
            const showEnhanced = v.key === 'axial' && filterOn
            const w = wins[v.key]
            const isTarget = target.views.includes(v.key) // outlined: the Image panel's Window/Level target
            return (
              <section key={v.key} className={`dv-pane dv-pane--${v.area}${isMax ? ' is-max' : ''}${isTarget ? ' is-active' : ''}${annotView === v.key ? ' is-annot' : ''}`}
                style={{ '--pane-color': v.color }} aria-label={`${v.label} view`} onPointerDownCapture={() => setAnnotView(v.key)}>
                <header className="dv-pane__head" onDoubleClick={() => toggleMaximize(v.key)}>
                  <span className="dv-pane__title">{v.label}</span>
                  {s && <span className="dv-pane__meta">{s.index + 1} / {s.count}</span>}
                  {w && <span className="dv-pane__meta" title={`${v.label} window / level`}>
                    W {Math.round(w.width)} / L {Math.round(w.center)}</span>}
                  {showEnhanced && <span className="dv-pane__flag">Enhanced (server){filtering ? ' …' : ''}</span>}
                  <span className="dv-pane__spacer" />
                  <button type="button" className="dv-pane__btn" disabled={!ready} title={`Reset ${v.label} view`}
                    aria-label={`Reset ${v.label} view`} onClick={() => resetView(v.key)}><ResetIcon size={14} /></button>
                  <button type="button" className="dv-pane__btn" title={isMax ? 'Restore all views' : `Maximize ${v.label}`}
                    aria-label={isMax ? 'Restore all views' : `Maximize ${v.label}`} onClick={() => toggleMaximize(v.key)}>
                    <MaximizeIcon restore={isMax} />
                  </button>
                </header>
                <div className="dv-pane__body">
                  <div ref={(node) => { elements.current[v.key] = node }} className="dv-element" tabIndex={0}
                    onKeyDown={onViewKeyDown} onContextMenu={(event) => event.preventDefault()} />
                  {showEnhanced && filteredUrl && <img className="dv-filtered" src={filteredUrl} alt="Enhanced axial slice" />}
                  {s && s.count > 1 && (
                    <input type="range" className="dv-pane__slider" min="0" max={s.count - 1} step="1" value={s.index}
                      aria-label={`${v.label} slice`} onChange={(event) => goToSlice(v.key, Number(event.target.value))} />
                  )}
                </div>
              </section>
            )
          })}

          <section className={`dv-pane dv-pane--vr${maxKey === VIEW_3D.key ? ' is-max' : ''}`}
            style={{ '--pane-color': VIEW_3D.color }} aria-label="3D volume rendering">
            <header className="dv-pane__head" onDoubleClick={() => toggleMaximize(VIEW_3D.key)}>
              <span className="dv-pane__title">3D</span>
              <select className="dv-pane__select" value={preset3d} disabled={threeD.state !== 'ready'}
                aria-label="3D rendering preset" onChange={(event) => choosePreset3d(event.target.value)}>
                {PRESETS_3D.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
              <span className="dv-pane__spacer" />
              <button type="button" className="dv-pane__btn" disabled={threeD.state !== 'ready'} title="Reset 3D view"
                aria-label="Reset 3D view" onClick={() => resetView(VIEW_3D.key)}><ResetIcon size={14} /></button>
              <button type="button" className="dv-pane__btn"
                title={maxKey === VIEW_3D.key ? 'Restore all views' : 'Maximize 3D'}
                aria-label={maxKey === VIEW_3D.key ? 'Restore all views' : 'Maximize 3D'}
                onClick={() => toggleMaximize(VIEW_3D.key)}><MaximizeIcon restore={maxKey === VIEW_3D.key} /></button>
            </header>
            <div className="dv-pane__body">
              <div ref={(node) => { elements.current[VIEW_3D.key] = node }} className="dv-element"
                onContextMenu={(event) => event.preventDefault()} />
              {(threeD.state === 'idle' || threeD.state === 'pending') && <div className="dv-cover">Preparing 3D volume rendering…</div>}
              {threeD.state === 'error' && <div className="dv-cover dv-cover--error" role="alert">{threeD.error}</div>}
              {threeD.state === 'ready' && <span className="dv-pane__hint">Drag: rotate · Right: zoom · Middle: pan</span>}
            </div>
          </section>

          {!maxKey && (
            <>
              <div className="dv-split dv-split--col" role="separator" aria-orientation="vertical" tabIndex={0}
                aria-label="Resize columns" aria-valuenow={Math.round(split.col * 100)} aria-valuemin={20} aria-valuemax={80}
                onPointerDown={dragSplit('col')} onKeyDown={splitKey('col')} onDoubleClick={() => setSplit((s) => ({ ...s, col: 0.5 }))} />
              <div className="dv-split dv-split--row" role="separator" aria-orientation="horizontal" tabIndex={0}
                aria-label="Resize rows" aria-valuenow={Math.round(split.row * 100)} aria-valuemin={20} aria-valuemax={80}
                onPointerDown={dragSplit('row')} onKeyDown={splitKey('row')} onDoubleClick={() => setSplit((s) => ({ ...s, row: 0.5 }))} />
            </>
          )}

          {phase.state !== 'ready' && phase.state !== 'error' && (
            <div className="dv-cover">Building the volume of {seriesLabel(series)}…</div>
          )}
          {phase.state === 'error' && <div className="dv-cover dv-cover--error" role="alert">{phase.error}</div>}
          {loadError && <div className="dv-toast" role="alert">{loadError}</div>}
        </div>

        {panelOpen && (
          <aside className="dv-panel dv-panel--right" aria-label="Image adjustments">
            <PanelTabs ai={ai ? (
              <AiSegmentationSection ai={aiShown} visible={aiVisible} onToggle={onToggleAi} series={series} study={study}
                note="Shown on the axial, sagittal and coronal views." />
            ) : <p className="dv-note dv-section">No AI segmentation for this series.</p>} image={<>
            <section className="dv-section">
              <h3 className="dv-section__title">Window / Level · {wlTarget === 'all' ? 'all 2D views' : `${target.label} view`}</h3>
              <label className="dv-field">
                <span>Plane</span>
                <select value={wlTarget} disabled={!ready} onChange={(event) => setWlTarget(event.target.value)}>
                  {WL_TARGETS.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
                </select>
              </label>
              <label className="dv-field">
                <span>Preset</span>
                <select value={activePreset} disabled={!ready || !win} onChange={(event) => applyPreset(event.target.value)}>
                  <option value="default">Default (from file)</option>
                  {Object.entries(info?.presets || {}).map(([key, w]) => (
                    <option key={key} value={key}>{PRESET_LABELS[key] || key} (W {w.width} / L {w.center})</option>
                  ))}
                  {activePreset === 'custom' && <option value="custom" disabled>Custom</option>}
                </select>
              </label>
              {win && (
                <>
                  <label className="dv-field">
                    <span>Level <output>{Math.round(win.center)}</output></span>
                    <input type="range" disabled={!ready} step="1" value={win.center}
                      min={info ? Math.floor(info.min_value) : Math.round(win.center - 2000)}
                      max={info ? Math.ceil(info.max_value) : Math.round(win.center + 2000)}
                      onChange={(event) => setWindow({ ...win, center: Number(event.target.value) })} />
                  </label>
                  <label className="dv-field">
                    <span>Window <output>{Math.round(win.width)}</output></span>
                    <input type="range" disabled={!ready} step="1" min="1" value={win.width}
                      max={range ? Math.ceil(range * 2) : Math.max(4000, Math.round(win.width * 2))}
                      onChange={(event) => setWindow({ ...win, width: Number(event.target.value) })} />
                  </label>
                </>
              )}
              <p className="dv-note">
                {wlTarget === 'all'
                  ? `These controls set all three 2D views to the same window / level.${mixedWin
                    ? ' The views differ now; the axial values are shown.' : ''}`
                  : `These controls change the ${target.label.toLowerCase()} view only.`}
                {' '}Dragging with the mouse always changes only the view you drag in.
              </p>
              <label className="dv-check">
                <input type="checkbox" checked={invert} disabled={!ready} onChange={toggleInvert} />
                Invert (all 2D views)
              </label>
            </section>

            <AnnotationPanel study={study} series={series} getElement={() => elements.current[annotView]}
              slices={panelSlices} keyImage={keyImage} ready={ready} disabled={filterOn} active={active}
              tool={annotating ? mode : null} onChooseTool={(key) => setMode(key || 'crosshairs')}
              onGoTo={goToAnnotation} onRender={render} />

            <section className="dv-section">
              <h3 className="dv-section__title">Enhancement · axial view</h3>
              {canEnhance && info?.filters ? (
                <>
                  <label className="dv-field">
                    <span>Filter</span>
                    <select value={enhance.filter} disabled={!ready}
                      onChange={(event) => setEnhance((value) => ({ ...value, filter: event.target.value }))}>
                      {Object.entries(info.filters).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                    </select>
                  </label>
                  <label className="dv-field">
                    <span>Strength <output>{Math.round(enhance.strength * 100)}%</output></span>
                    <input type="range" min="0" max="1" step="0.05" value={enhance.strength} disabled={!ready || !filterOn}
                      onChange={(event) => setEnhance((value) => ({ ...value, strength: Number(event.target.value) }))} />
                  </label>
                  <button type="button" className="dv-btn" disabled={!filterOn}
                    onClick={() => setEnhance(NO_FILTER)}>Show original axial</button>
                  <p className="dv-note">
                    {/* The server renders the stored slice under the axial crosshair with this filter and the current window,
                    level and invert. Zoom, pan and crosshair lines are not drawn on the enhanced image. */}
                  </p>
                </>
              ) : (
                <p className="dv-note">
                  {canEnhance
                    ? 'The enhancement filters could not be loaded.'
                    : 'This series was not acquired axially; enhancement filters work on stored slices only.'}
                </p>
              )}
            </section>

            <section className="dv-section">
              <h3 className="dv-section__title">Volume</h3>
              <p className="dv-note">
                {volume.dimensions ? `${volume.dimensions.join(' × ')} voxels` : ''}
                {volume.pixel_spacing_mm ? ` · ${volume.pixel_spacing_mm[0]} mm pixels` : ''}
                {volume.spacing_mm != null ? ` · ${volume.spacing_mm} mm slices` : ''}
              </p>
              <p className="dv-note">All four views show this series only.</p>
            </section>
            {/* <section className="dv-section dv-section--help">
              <h3 className="dv-section__title">Mouse &amp; keys</h3>
              <p className="dv-note">
                2D: left drag {MODE_LABELS[mode]}{mode === 'crosshairs' ? ' (drag the lines)' : ''} · wheel: slices ·
                middle: pan · right: zoom. Window/Level changes only the view you drag in. 3D: drag rotate · right zoom · middle pan. Double-click a panel title to
                maximize it; drag the dividers to resize.
              </p>
            </section> */}
            </>} />
          </aside>
        )}
      </div>
    </div>
  )
}

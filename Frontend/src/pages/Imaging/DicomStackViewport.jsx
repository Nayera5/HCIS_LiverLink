// The viewing area of the DICOM workstation: tool bar, one Cornerstone3D stack viewport with the original DICOM
// slices of one series (corner overlays), the Image panel (window/level, presets, invert, enhancement filters)
// and the slice bar.
//
// Mouse: left = the chosen tool (Window/Level by default, or Pan / Zoom), middle = Pan, right = Zoom,
// wheel = next / previous slice. Keyboard (viewport focused): arrow up/down, Page up/down, Home/End.
// Window/Level, presets and invert work on the original pixel values (HU for CT) in the browser. Presets,
// the default pixel range and the filter list come from the existing /info/ endpoint (enhance.py), and the
// filters reuse the existing server-side /preview/ pipeline: a filtered view shows that PNG of the slice.
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { Enums as CoreEnums, RenderingEngine, eventTarget } from '@cornerstonejs/core'
import {
  Enums as ToolEnums, PanTool, StackScrollTool, ToolGroupManager, WindowLevelTool, ZoomTool, annotation as csAnnotation,
  utilities as toolUtilities,
} from '@cornerstonejs/tools'
import { fetchDicomInfo, fetchDicomPreview } from '../../api/imaging'
import { formatDate } from '../../utils/format'
import { drawStackOverlay } from '../../viewer/aiOverlay'
import { imageIdFor, initCornerstone } from '../../viewer/cornerstone'
import {
  FirstIcon, InvertIcon, LastIcon, NextIcon, PanIcon, PrevIcon, ResetIcon, RotateLeftIcon, RotateRightIcon,
  WindowLevelIcon, ZoomIcon, ZoomInIcon, ZoomOutIcon,
} from '../../viewer/icons'
import { ANNOTATION_TOOLS, annotationToolName, deleteAnnotations } from '../../viewer/annotations'
import { dicomDate, displayInstances, seriesLabel, voiFromWindow, windowFromVoi } from '../../viewer/stack'
import AiSegmentationSection from './AiSegmentationSection'
import AnnotationPanel from './AnnotationPanel'
import PanelTabs from './PanelTabs'

const VIEWPORT_ID = 'liverlink-stack'
const TOOLS = { wl: WindowLevelTool.toolName, pan: PanTool.toolName, zoom: ZoomTool.toolName }
const MODE_LABELS = { wl: 'Window/Level', pan: 'Pan', zoom: 'Zoom' }
const MODE_ICONS = { wl: WindowLevelIcon, pan: PanIcon, zoom: ZoomIcon }
const PRESET_LABELS = { liver: 'Liver', vessels: 'Vessels (CTA)', abdomen: 'Abdomen', lung: 'Lung', bone: 'Bone' }
const ANNOTATION_NAMES = ANNOTATION_TOOLS.map((t) => t.tool.toolName)
const NO_FILTER = { filter: 'none', strength: 0.5 }
const FILTER_DELAY_MS = 250

/**
 * Left button gets `mode` (a viewing tool, or an annotation tool's key); middle is always Pan, right always Zoom
 * (unless already on the left). Annotation tools not on the left stay passive: their drawings show and stay editable.
 */
function applyMode(toolGroup, mode) {
  const { Primary, Secondary, Auxiliary } = ToolEnums.MouseBindings
  Object.values(TOOLS).concat(ANNOTATION_NAMES).forEach((name) => toolGroup.setToolPassive(name, { removeAllBindings: true }))
  const bindings = { [TOOLS.wl]: [], [TOOLS.pan]: [{ mouseButton: Auxiliary }], [TOOLS.zoom]: [{ mouseButton: Secondary }] }
  const primary = TOOLS[mode] || annotationToolName(mode) || TOOLS.wl
  bindings[primary] = [...(bindings[primary] || []), { mouseButton: Primary }]
  Object.entries(bindings).forEach(([name, list]) => list.length && toolGroup.setToolActive(name, { bindings: list }))
}

/** While the server-enhanced preview is shown: only Window/Level on the left button (pan/zoom cannot apply to it). */
function applyEnhancedPreviewMode(toolGroup) {
  Object.values(TOOLS).concat(ANNOTATION_NAMES).forEach((name) => toolGroup.setToolPassive(name, { removeAllBindings: true }))
  toolGroup.setToolActive(TOOLS.wl, { bindings: [{ mouseButton: ToolEnums.MouseBindings.Primary }] })
}

function loadErrorMessage(error) {
  const status = error?.status ?? error?.request?.status ?? error?.error?.status
  if (status === 401) return 'Your session has expired. Sign in again to load the images.'
  if (status === 403) return 'You do not have access to these images.'
  if (status === 404) return 'The DICOM file was not found on the server.'
  return error?.message && error.message !== 'request failed'
    ? `The DICOM image could not be loaded: ${error.message}`
    : 'The DICOM image could not be loaded.'
}

/**
 * Mount one per series (the page passes key={series uid}): all per-series state starts fresh on a new series.
 */
// `toolbarStart`: controls the page puts at the start of the tool bar (the sidebar toggle).
// `active`: this viewer is the one on screen (false while MPR / Volume rendering is shown instead).
// `ai` (from useAiSegmentation), `aiVisible` and `onToggleAi`: the AI segmentation overlay, shared with MPR mode.
// Comparison mode: `compact` hides the right-hand panel (two viewers side by side); `onSliceChange(delta)` reports a
// slice change made in this viewer, and `scrollRequest` ({ id, delta }, a new id per request) moves this viewer by
// `delta` slices without reporting it back (linked scrolling).
export default function DicomStackViewport({
  series, study = null, toolbarStart = null, active = true, ai = null, aiVisible = true, onToggleAi = () => {},
  compact = false, onSliceChange = null, scrollRequest = null,
}) {
  const uid = useId().replace(/:/g, '')
  const engineId = `liverlink-engine-${uid}`
  const toolGroupId = `liverlink-tools-${uid}`
  const elementRef = useRef(null)
  const overlayRef = useRef(null)
  const viewportRef = useRef(null)
  const toolGroupRef = useRef(null)
  const defaultVoiRef = useRef(null)
  // Linked scrolling: the last slice index seen, the index a scroll request is moving to (not reported back), the
  // last request handled, and the latest onSliceChange (read from the viewport event handler).
  const shownIndexRef = useRef(0)
  const requestedIndexRef = useRef(null)
  const handledRequestRef = useRef(null)
  const onSliceChangeRef = useRef(onSliceChange)
  useEffect(() => { onSliceChangeRef.current = onSliceChange }, [onSliceChange])

  const [engineState, setEngineState] = useState({ ready: false, error: '' })
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [sliceError, setSliceError] = useState('')
  const [index, setIndex] = useState(0)
  const [win, setWin] = useState(null)
  const [invert, setInvert] = useState(false)
  const [rotation, setRotation] = useState(0)
  const [zoomPct, setZoomPct] = useState(null)
  const [mode, setMode] = useState('wl')
  const [info, setInfo] = useState(null)
  const [enhance, setEnhance] = useState(NO_FILTER)
  // The filtered PNG and the request it answers, so an image of another slice / setting is never shown.
  const [filtered, setFiltered] = useState({ key: '', url: '' })
  const [filtering, setFiltering] = useState(false)

  const instances = useMemo(() => displayInstances(series), [series])
  const count = instances.length
  const current = instances[Math.min(index, Math.max(0, count - 1))]
  // Slices for the annotation panel: image id <-> stored instance, in display order.
  const slices = useMemo(() => displayInstances(series).map((item, k) => ({
    imageId: imageIdFor(item.file_url), instanceId: item.instance_id, label: `slice ${k + 1}`,
  })), [series])
  const annotating = Boolean(annotationToolName(mode))

  // --- Rendering engine and tools: created once per mount, destroyed on unmount (StrictMode-safe).
  useEffect(() => {
    let cancelled = false
    let engine = null
    const element = elementRef.current
    initCornerstone()
      .then(() => {
        if (cancelled || !element) return
        engine = new RenderingEngine(engineId)
        engine.enableElement({ viewportId: VIEWPORT_ID, type: CoreEnums.ViewportType.STACK, element })
        const toolGroup = ToolGroupManager.createToolGroup(toolGroupId)
        Object.values(TOOLS).concat(StackScrollTool.toolName, ANNOTATION_NAMES).forEach((name) => toolGroup.addTool(name))
        toolGroup.addViewport(VIEWPORT_ID, engineId)
        toolGroup.setToolActive(StackScrollTool.toolName, { bindings: [{ mouseButton: ToolEnums.MouseBindings.Wheel }] })
        applyMode(toolGroup, 'wl')
        toolGroupRef.current = toolGroup
        viewportRef.current = engine.getViewport(VIEWPORT_ID)
        setEngineState({ ready: true, error: '' })
      })
      .catch((error) => {
        if (!cancelled) setEngineState({ ready: false, error: `The image viewer could not start: ${error?.message || error}` })
      })
    return () => {
      cancelled = true
      try {
        if (element) toolUtilities.stackPrefetch.disable(element)
      } catch { /* prefetch was never enabled */ }
      ToolGroupManager.destroyToolGroup(toolGroupId)
      engine?.destroy()
      toolGroupRef.current = null
      viewportRef.current = null
    }
  }, [engineId, toolGroupId])

  // --- Keep the engine sized to its element.
  useEffect(() => {
    const element = elementRef.current
    if (!engineState.ready || !element || typeof ResizeObserver === 'undefined') return undefined
    // Skipped while hidden (MPR / Volume Rendering mode shown instead): resized again when shown.
    const observer = new ResizeObserver(() => {
      if (element.clientWidth > 0 && element.clientHeight > 0) viewportRef.current?.getRenderingEngine()?.resize(true, true)
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [engineState.ready])

  const syncWindow = useCallback(() => {
    const viewport = viewportRef.current
    if (viewport) setWin(windowFromVoi(viewport.getProperties()?.voiRange))
  }, [])

  // --- Viewport events: slice changes and window/level changes made with the mouse.
  useEffect(() => {
    const element = elementRef.current
    if (!engineState.ready || !element) return undefined
    const onNewImage = () => {
      const next = viewportRef.current?.getCurrentImageIdIndex() ?? 0
      const previous = shownIndexRef.current
      shownIndexRef.current = next
      setIndex(next)
      if (requestedIndexRef.current === next) requestedIndexRef.current = null // moved by the other viewer
      else if (next !== previous) onSliceChangeRef.current?.(next - previous)
    }
    const onLoadError = (event) => {
      const failed = event.detail?.imageId
      if (failed && viewportRef.current?.getImageIds().includes(failed)) setSliceError(loadErrorMessage(event.detail?.error))
    }
    const onCamera = () => {
      const zoom = viewportRef.current?.getZoom?.()
      if (Number.isFinite(zoom)) setZoomPct(Math.round(zoom * 100))
    }
    element.addEventListener(CoreEnums.Events.STACK_NEW_IMAGE, onNewImage)
    element.addEventListener(CoreEnums.Events.VOI_MODIFIED, syncWindow)
    element.addEventListener(CoreEnums.Events.CAMERA_MODIFIED, onCamera)
    eventTarget.addEventListener(CoreEnums.Events.IMAGE_LOAD_ERROR, onLoadError)
    return () => {
      element.removeEventListener(CoreEnums.Events.STACK_NEW_IMAGE, onNewImage)
      element.removeEventListener(CoreEnums.Events.VOI_MODIFIED, syncWindow)
      element.removeEventListener(CoreEnums.Events.CAMERA_MODIFIED, onCamera)
      eventTarget.removeEventListener(CoreEnums.Events.IMAGE_LOAD_ERROR, onLoadError)
    }
  }, [engineState.ready, syncWindow])

  // --- Load the series into the viewport (once per mount; the page remounts this component per series).
  const noImages = count === 0
  useEffect(() => {
    const viewport = viewportRef.current
    const imageIds = displayInstances(series).map((item) => imageIdFor(item.file_url))
    if (!engineState.ready || !viewport || !imageIds.length) return undefined
    let active = true
    viewport.setStack(imageIds, 0)
      .then(() => {
        if (!active) return
        viewport.setViewPresentation({ rotation: 0 })
        viewport.resetCamera()
        viewport.render()
        defaultVoiRef.current = viewport.getProperties()?.voiRange || null
        syncWindow()
        const zoom = viewport.getZoom?.()
        if (Number.isFinite(zoom)) setZoomPct(Math.round(zoom * 100))
        setLoading(false)
        try {
          toolUtilities.stackPrefetch.enable(elementRef.current)
        } catch { /* prefetch is an optimisation only */ }
      })
      .catch((error) => {
        if (!active) return
        setLoading(false)
        setLoadError(loadErrorMessage(error))
      })
    return () => { active = false }
  }, [engineState.ready, series, syncWindow])

  // --- Presets, pixel range and filters of this series (existing /info/ endpoint).
  const firstInstanceId = instances[0]?.instance_id
  useEffect(() => {
    if (!firstInstanceId) return undefined
    let active = true
    fetchDicomInfo(firstInstanceId)
      .then((data) => active && setInfo(data))
      .catch(() => active && setInfo(null)) // presets and filters are hidden; the viewer still works
    return () => { active = false }
  }, [firstInstanceId])

  // --- Filtered view: the existing server-side enhancement pipeline renders this slice as a PNG.
  const filterOn = enhance.filter !== 'none'
  const currentId = current?.instance_id
  const filterRequest = { wc: win?.center, ww: win?.width, filter: enhance.filter, strength: enhance.strength, invert }
  const filterKey = filterOn && currentId ? JSON.stringify([currentId, filterRequest]) : ''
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
        .catch((error) => active && setSliceError(error?.message || 'The filtered image could not be rendered.'))
        .finally(() => active && setFiltering(false))
    }, FILTER_DELAY_MS)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [filterKey])
  const filteredUrl = filterKey && filtered.key === filterKey ? filtered.url : ''

  // --- Mouse bindings follow the display mode: native viewer = chosen tool; enhanced preview = Window/Level only.
  useEffect(() => {
    const toolGroup = toolGroupRef.current
    if (!engineState.ready || !toolGroup) return
    if (filterOn) applyEnhancedPreviewMode(toolGroup)
    else applyMode(toolGroup, mode)
  }, [engineState.ready, filterOn, mode])

  const filteredUrlRef = useRef('')
  useEffect(() => { filteredUrlRef.current = filtered.url }, [filtered.url])
  useEffect(() => () => {
    if (filteredUrlRef.current) URL.revokeObjectURL(filteredUrlRef.current)
  }, [])

  // --- AI segmentation overlay: the labels of the shown slice, redrawn after every render (slice, pan, zoom…).
  // Hidden on the server-enhanced preview, which is not drawn by the viewport.
  const labelmap = ai?.state === 'ready' ? ai.labelmap : null
  const overlayOn = Boolean(labelmap) && aiVisible && !filterOn
  const aiHidden = ai?.hidden
  useEffect(() => {
    const element = elementRef.current
    const canvas = overlayRef.current
    if (!engineState.ready || !element || !canvas) return undefined
    const draw = () => {
      const viewport = viewportRef.current
      const instanceId = overlayOn ? instances[viewport?.getCurrentImageIdIndex() ?? -1]?.instance_id : null
      drawStackOverlay(canvas, viewport, instanceId != null ? labelmap.slices.get(instanceId) : null,
        labelmap || { columns: 0, rows: 0 }, aiHidden)
    }
    draw()
    element.addEventListener(CoreEnums.Events.IMAGE_RENDERED, draw)
    return () => element.removeEventListener(CoreEnums.Events.IMAGE_RENDERED, draw)
  }, [engineState.ready, overlayOn, labelmap, aiHidden, instances])

  const shownError = noImages ? 'This series has no image file available.' : loadError

  // --- Controls.
  const withViewport = (action) => {
    const viewport = viewportRef.current
    if (!viewport || loading || shownError) return
    action(viewport)
    viewport.render()
  }

  const goTo = (next) => {
    const viewport = viewportRef.current
    if (!viewport || !count) return
    const target = Math.max(0, Math.min(count - 1, next))
    setIndex(target)
    viewport.setImageIdIndex(target).catch((error) => setSliceError(loadErrorMessage(error)))
  }

  // --- Linked scrolling (comparison mode): the other viewer moved by `delta` slices; follow it, clamped to this
  // series. The target index (not the shown one) is the start, so quick successive requests add up.
  useEffect(() => {
    const viewport = viewportRef.current
    if (!scrollRequest || handledRequestRef.current === scrollRequest.id) return
    handledRequestRef.current = scrollRequest.id
    if (!viewport || loading || !count) return
    const from = viewport.getTargetImageIdIndex?.() ?? viewport.getCurrentImageIdIndex()
    const target = Math.max(0, Math.min(count - 1, from + scrollRequest.delta))
    if (target === from) return
    requestedIndexRef.current = target
    viewport.setImageIdIndex(target).catch((error) => {
      requestedIndexRef.current = null
      setSliceError(loadErrorMessage(error))
    })
  }, [scrollRequest, loading, count])

  const setWindow = (next) => withViewport((viewport) => {
    viewport.setProperties({ voiRange: voiFromWindow(next) })
    setWin({ center: next.center, width: Math.max(1, next.width) })
  })

  const applyPreset = (key) => {
    if (key === 'default') {
      withViewport((viewport) => {
        if (defaultVoiRef.current) viewport.setProperties({ voiRange: defaultVoiRef.current })
        syncWindow()
      })
    } else if (info?.presets?.[key]) {
      setWindow(info.presets[key])
    }
  }

  const toggleInvert = () => withViewport((viewport) => {
    viewport.setProperties({ invert: !invert })
    setInvert(!invert)
  })

  const rotate = (delta) => withViewport((viewport) => {
    const next = (((viewport.getViewPresentation()?.rotation || 0) + delta) % 360 + 360) % 360
    viewport.setViewPresentation({ rotation: next })
    setRotation(next)
  })

  const zoomBy = (factor) => withViewport((viewport) => viewport.setZoom(viewport.getZoom() * factor))

  const chooseMode = (next) => setMode(next) // the bindings effect applies it

  // Same as the former DICOM panel's "Reset enhancement": no filter, default strength, window/level from the
  // file and no inversion. Zoom, pan and rotation are kept (Reset clears those too).
  const resetEnhancement = () => withViewport((viewport) => {
    viewport.setProperties({ invert: false, ...(defaultVoiRef.current && { voiRange: defaultVoiRef.current }) })
    setInvert(false)
    setEnhance(NO_FILTER)
    syncWindow()
  })

  const reset = () => withViewport((viewport) => {
    viewport.setViewPresentation({ rotation: 0 })
    viewport.resetCamera()
    viewport.setProperties({ invert: false, ...(defaultVoiRef.current && { voiRange: defaultVoiRef.current }) })
    setRotation(0)
    setInvert(false)
    setEnhance(NO_FILTER)
    syncWindow()
  })

  const onKeyDown = (event) => {
    if (event.key === 'Delete' || event.key === 'Backspace') {
      const selected = csAnnotation.selection.getAnnotationsSelected?.() || []
      if (selected.length) {
        deleteAnnotations(selected, elementRef.current) // undoable
        viewportRef.current?.render()
        event.preventDefault()
      }
      return
    }
    const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1, PageUp: -10, PageDown: 10 }[event.key]
    if (step) goTo(index + step)
    else if (event.key === 'Home') goTo(0)
    else if (event.key === 'End') goTo(count - 1)
    else return
    event.preventDefault()
  }

  const range = info ? Math.max(1, info.max_value - info.min_value) : null
  const activePreset = info && win ? (
    Object.entries(info.presets || {}).find(([, w]) =>
      Math.round(w.center) === Math.round(win.center) && Math.round(w.width) === Math.round(win.width))?.[0] || 'custom'
  ) : 'custom'
  const disabled = !engineState.ready || loading || Boolean(shownError)
  // Zoom, pan and rotation act on the native viewport only; they cannot apply to the server-enhanced preview.
  const geometryDisabled = disabled || filterOn
  const geometryTitle = filterOn ? 'Not available on the enhanced preview: choose "Show original image" first' : undefined

  const studyDate = dicomDate(study?.study_date)
  const slicePosition = current?.position_mm != null ? `${current.position_mm.toFixed(1)} mm` : ''

  if (engineState.error) {
    return <div className="dv-work"><div className="dv-fatal" role="alert">{engineState.error}</div></div>
  }

  return (
    <div className="dv-work">
      <div className="dv-toolbar" role="toolbar" aria-label="Viewer tools">
        {toolbarStart}
        {toolbarStart && <span className="dv-toolbar__sep" aria-hidden="true" />}
        <div className="dv-toolbar__group" role="group" aria-label="Left mouse button tool">
          {Object.entries(MODE_LABELS).map(([key, label]) => {
            const Icon = MODE_ICONS[key]
            const off = key === 'wl' ? disabled : geometryDisabled
            const pressed = filterOn ? key === 'wl' : mode === key
            return (
              <button key={key} type="button" className={`dv-tool${pressed ? ' is-active' : ''}`} disabled={off}
                title={key === 'wl' ? `${label} (left drag)` : geometryTitle || `${label} (left drag)`}
                aria-pressed={pressed} onClick={() => chooseMode(key)}>
                <Icon /><span>{label}</span>
              </button>
            )
          })}
        </div>
        <span className="dv-toolbar__sep" aria-hidden="true" />
        <div className="dv-toolbar__group" role="group" aria-label="View">
          <button type="button" className="dv-tool dv-tool--icon" disabled={geometryDisabled}
            title={geometryTitle || 'Zoom in'} aria-label="Zoom in" onClick={() => zoomBy(1.25)}><ZoomInIcon /></button>
          <button type="button" className="dv-tool dv-tool--icon" disabled={geometryDisabled}
            title={geometryTitle || 'Zoom out'} aria-label="Zoom out" onClick={() => zoomBy(0.8)}><ZoomOutIcon /></button>
          <button type="button" className="dv-tool dv-tool--icon" disabled={geometryDisabled}
            title={geometryTitle || 'Rotate left'} aria-label="Rotate left" onClick={() => rotate(-90)}><RotateLeftIcon /></button>
          <button type="button" className="dv-tool dv-tool--icon" disabled={geometryDisabled}
            title={geometryTitle || 'Rotate right'} aria-label="Rotate right" onClick={() => rotate(90)}><RotateRightIcon /></button>
          <button type="button" className={`dv-tool dv-tool--icon${invert ? ' is-active' : ''}`} disabled={disabled}
            title="Invert" aria-label="Invert" aria-pressed={invert} onClick={toggleInvert}><InvertIcon /></button>
          <button type="button" className="dv-tool" disabled={disabled} title="Reset view, window/level and filters"
            onClick={reset}><ResetIcon /><span>Reset</span></button>
        </div>
        <div className="dv-toolbar__status" aria-live="polite">
          {filterOn ? (
            <>
              <span className="dv-chip dv-chip--warn">Enhanced preview</span>
              <button type="button" className="dv-link" onClick={() => setEnhance((value) => ({ ...value, filter: 'none' }))}>
                Show original image
              </button>
            </>
          ) : (
            <>
              {annotating && (
                <>
                  <span className="dv-chip dv-chip--accent">
                    Annotating · {ANNOTATION_TOOLS.find((t) => t.key === mode)?.label}
                  </span>
                  <button type="button" className="dv-link" onClick={() => chooseMode('wl')}>Stop</button>
                </>
              )}
              <span className="dv-chip">Original DICOM</span>
            </>
          )}
          {labelmap && (
            <button type="button" className={`dv-tool${aiVisible ? ' is-active' : ''}`} aria-pressed={aiVisible}
              disabled={filterOn} title={filterOn ? 'Not shown on the enhanced preview' : 'Show or hide the AI segmentation (liver and lesions)'}
              onClick={onToggleAi}><span>AI overlay</span></button>
          )}
        </div>
      </div>

      <div className={`dv-stage-row${compact ? ' is-panel-closed' : ''}`}>
        <div className="dv-stage">
          <div ref={elementRef} className="dv-element" tabIndex={0} onKeyDown={onKeyDown}
            onContextMenu={(event) => event.preventDefault()}
            aria-label={`DICOM image, slice ${count ? index + 1 : 0} of ${count}`} />
          <canvas ref={overlayRef} className="dv-ai-overlay" aria-hidden="true" />
          {filterOn && filteredUrl && <img className="dv-filtered" src={filteredUrl} alt="Enhanced DICOM slice" />}
          {filterOn && !filteredUrl && !shownError && (
            <div className="dv-cover">Rendering the enhanced preview of slice {index + 1}…</div>
          )}
          {(loading || !engineState.ready) && !shownError && <div className="dv-cover">Loading DICOM image…</div>}
          {shownError && <div className="dv-cover dv-cover--error" role="alert">{shownError}</div>}
          {!loading && !shownError && (
            <>
              <div className="dv-corner dv-corner--tl">
                {study?.patient && <strong>{study.patient.full_name}</strong>}
                {study?.patient && <span>MRN {study.patient.mrn}</span>}
                <span>{series.modality || 'DICOM'}{study?.study_description ? ` · ${study.study_description}` : ''}</span>
              </div>
              <div className="dv-corner dv-corner--tr">
                <span>{seriesLabel(series)}</span>
                {studyDate && <span>{formatDate(studyDate)}</span>}
                {filterOn && <span className="dv-corner__warn">{info?.filters?.[enhance.filter] || enhance.filter}
                  {filtering ? ' · rendering…' : ''}</span>}
              </div>
              <div className="dv-corner dv-corner--bl">
                <span>Im: {index + 1} / {count}</span>
                {slicePosition && <span>Loc: {slicePosition}</span>}
                {series.slice_spacing_mm != null && <span>Spacing: {series.slice_spacing_mm} mm</span>}
              </div>
              <div className="dv-corner dv-corner--br">
                {win && <span>W: {Math.round(win.width)} L: {Math.round(win.center)}</span>}
                {zoomPct != null && <span>Zoom: {zoomPct}%</span>}
                {(rotation || invert) ? <span>{rotation ? `Rot: ${rotation}°` : ''}{rotation && invert ? ' · ' : ''}{invert ? 'Inverted' : ''}</span> : null}
              </div>
            </>
          )}
          {sliceError && <div className="dv-toast" role="alert">{sliceError}</div>}
        </div>

        {!compact && (
        <aside className="dv-panel dv-panel--right" aria-label="Image adjustments">
          <PanelTabs ai={ai ? <AiSegmentationSection ai={ai} visible={aiVisible} onToggle={onToggleAi} series={series} study={study} />
            : <p className="dv-note dv-section">No AI segmentation for this series.</p>} image={<>
          <section className="dv-section">
            <h3 className="dv-section__title">Window / Level</h3>
            <label className="dv-field">
              <span>Preset</span>
              <select value={activePreset} disabled={disabled || !win} onChange={(event) => applyPreset(event.target.value)}>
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
                  <input type="range" disabled={disabled} step="1" value={win.center}
                    min={info ? Math.floor(info.min_value) : Math.round(win.center - 2000)}
                    max={info ? Math.ceil(info.max_value) : Math.round(win.center + 2000)}
                    onChange={(event) => setWindow({ ...win, center: Number(event.target.value) })} />
                </label>
                <label className="dv-field">
                  <span>Window <output>{Math.round(win.width)}</output></span>
                  <input type="range" disabled={disabled} step="1" min="1" value={win.width}
                    max={range ? Math.ceil(range * 2) : Math.max(4000, Math.round(win.width * 2))}
                    onChange={(event) => setWindow({ ...win, width: Number(event.target.value) })} />
                </label>
              </>
            )}
            <label className="dv-check">
              <input type="checkbox" checked={invert} disabled={disabled} onChange={toggleInvert} />
              Invert
            </label>
          </section>

          {info?.filters && (
            <section className="dv-section">
              <h3 className="dv-section__title">Enhancement</h3>
              <label className="dv-field">
                <span>Filter</span>
                <select value={enhance.filter} disabled={disabled}
                  onChange={(event) => setEnhance((value) => ({ ...value, filter: event.target.value }))}>
                  {Object.entries(info.filters).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
              <label className="dv-field">
                <span>Strength <output>{Math.round(enhance.strength * 100)}%</output></span>
                <input type="range" min="0" max="1" step="0.05" value={enhance.strength} disabled={disabled || !filterOn}
                  onChange={(event) => setEnhance((value) => ({ ...value, strength: Number(event.target.value) }))} />
              </label>
              <button type="button" className="dv-btn" disabled={disabled} onClick={resetEnhancement}>Reset enhancement</button>
              <p className="dv-note">
                {filterOn
                  ? `Showing the server-rendered image of slice ${index + 1} with the current window, level and invert. Zoom, pan and rotation do not apply to it.`
                  : 'Filters are rendered by the server for the current slice; the original DICOM stays unchanged.'}
              </p>
            </section>
          )}

          <AnnotationPanel study={study} series={series} getElement={() => elementRef.current} slices={slices}
            keyImage={slices[Math.min(index, Math.max(0, count - 1))]} ready={!disabled} disabled={filterOn} active={active}
            tool={annotating ? mode : null} onChooseTool={(key) => chooseMode(key || 'wl')}
            onGoTo={(item) => {
              const at = slices.findIndex((s) => s.imageId === item.metadata?.referencedImageId)
              if (at >= 0) goTo(at)
            }}
            onRender={() => viewportRef.current?.render()} />

          <section className="dv-section dv-section--help">
            {/* <h3 className="dv-section__title">Mouse &amp; keys</h3> */}
            {/* <p className="dv-note">
              {filterOn
                ? 'Wheel / ↑ ↓: slice · Left drag: window/level (the preview is re-rendered)'
                : `Wheel / ↑ ↓: slice · Left drag: ${MODE_LABELS[mode]} · Middle drag: pan · Right drag: zoom · Home / End: first / last`}
            </p> */}
          </section>
          </>} />
        </aside>
        )}
      </div>

      <div className="dv-slicebar" aria-label="Slice navigation">
        <button type="button" className="dv-tool dv-tool--icon" disabled={disabled || index <= 0}
          aria-label="First slice" title="First slice" onClick={() => goTo(0)}><FirstIcon /></button>
        <button type="button" className="dv-tool dv-tool--icon" disabled={disabled || index <= 0}
          aria-label="Previous slice" title="Previous slice" onClick={() => goTo(index - 1)}><PrevIcon /></button>
        <input type="range" className="dv-slicebar__range" min="0" max={Math.max(0, count - 1)} step="1" value={index}
          disabled={disabled || count <= 1} aria-label="Slice" onChange={(event) => goTo(Number(event.target.value))} />
        <button type="button" className="dv-tool dv-tool--icon" disabled={disabled || index >= count - 1}
          aria-label="Next slice" title="Next slice" onClick={() => goTo(index + 1)}><NextIcon /></button>
        <button type="button" className="dv-tool dv-tool--icon" disabled={disabled || index >= count - 1}
          aria-label="Last slice" title="Last slice" onClick={() => goTo(count - 1)}><LastIcon /></button>
        <span className="dv-slicebar__count">{count ? index + 1 : 0} / {count}</span>
        {slicePosition && <span className="dv-slicebar__pos">{slicePosition}</span>}
      </div>
    </div>
  )
}

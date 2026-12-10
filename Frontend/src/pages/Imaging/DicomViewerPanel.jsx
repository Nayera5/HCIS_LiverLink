import { useEffect, useRef, useState } from 'react'
import { deleteDicomInstance, fetchDicomInfo, fetchDicomPreview, listDicomStudies, uploadDicom, uploadDicomZip } from '../../api/imaging'
import { getErrorMessage } from '../../api/auth'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog, EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import Panel from '../../components/ui/Panel'
import { ScanIcon } from '../../components/ui/icons'
import { formatDate } from '../../utils/format'
import './Imaging.css'

export default function DicomViewerPanel({ patientId, imagingOrderId = null, onUploaded = null }) {
  const PRESET_LABELS = { liver: 'Liver', vessels: 'Vessels (CTA)', abdomen: 'Abdomen', lung: 'Lung', bone: 'Bone' }
  const NO_ENHANCEMENT = { filter: 'none', strength: 0.5, invert: false }
  const PREVIEW_DELAY_MS = 200

  const { can } = useAuth()
  const [studies, setStudies] = useState(null)
  const [selected, setSelected] = useState(null)
  const [previewUrl, setPreviewUrl] = useState('')
  const [error, setError] = useState('')
  const [flash, setFlash] = useState('')
  const [uploading, setUploading] = useState(false)
  const [progress, setProgress] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [zoom, setZoom] = useState(1)
  const [rotation, setRotation] = useState(0)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  // Image enhancement: info = server defaults for the selected instance,
  // wl = current window center/width (HU for CT), enhance = filter settings.
  const [info, setInfo] = useState(null)
  const [infoState, setInfoState] = useState('idle')
  const [wl, setWl] = useState(null)
  const [enhance, setEnhance] = useState(NO_ENHANCEMENT)
  const [rendering, setRendering] = useState(false)
  const drag = useRef(null)
  const inputRef = useRef(null)
  const zipInputRef = useRef(null)

  const reload = async () => {
    setError('')
    try {
      const rows = await listDicomStudies(patientId)
      setStudies(rows)
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load DICOM studies.'))
    }
  }

  useEffect(() => {
    reload()
  }, [patientId])

  // Load window defaults, presets and filter list for the selected instance.
  // (State is reset to 'loading' in selectInstance, not here.)
  useEffect(() => {
    if (!selected) return undefined
    let active = true
    fetchDicomInfo(selected.instance_id)
      .then((data) => {
        if (!active) return
        setInfo(data)
        setWl({ ...data.default_window })
        setInfoState('ready')
      })
      .catch(() => {
        // The plain preview still works without info; only the controls are hidden.
        if (active) setInfoState('error')
      })
    return () => { active = false }
  }, [selected])

  // Re-render the image whenever window/level or filters change (debounced,
  // so dragging a slider does not send a request per pixel). The old image
  // stays on screen until the new one arrives.
  useEffect(() => {
    if (!selected || infoState === 'loading' || infoState === 'idle') return undefined
    let active = true
    const timer = setTimeout(() => {
      setRendering(true)
      fetchDicomPreview(selected.instance_id, { wc: wl?.center, ww: wl?.width, ...enhance })
        .then((blob) => {
          if (!active) return
          setError('')
          setPreviewUrl((previous) => {
            if (previous) URL.revokeObjectURL(previous)
            return URL.createObjectURL(blob)
          })
        })
        .catch((err) => {
          if (active) setError(getErrorMessage(err, 'Could not render this DICOM image.'))
        })
        .finally(() => {
          if (active) setRendering(false)
        })
    }, PREVIEW_DELAY_MS)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [selected, infoState, wl, enhance])

  // Free the last object URL when the panel unmounts.
  const previewUrlRef = useRef('')
  useEffect(() => { previewUrlRef.current = previewUrl }, [previewUrl])
  useEffect(() => () => {
    if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
  }, [])

  const reset = () => {
    setZoom(1)
    setRotation(0)
    setPan({ x: 0, y: 0 })
  }

  const resetEnhancement = () => {
    setEnhance(NO_ENHANCEMENT)
    if (info) setWl({ ...info.default_window })
  }

  const selectInstance = (instance) => {
    setPreviewUrl((previous) => {
      if (previous) URL.revokeObjectURL(previous)
      return ''
    })
    setSelected(instance)
    setInfo(null)
    setWl(null)
    setInfoState(instance ? 'loading' : 'idle')
    setEnhance(NO_ENHANCEMENT)
  }

  const choose = (instance) => {
    if (selected?.instance_id === instance.instance_id) return
    selectInstance(instance)
    reset()
  }

  const applyPreset = (key) => {
    if (!info) return
    setWl({ ...(key === 'default' ? info.default_window : info.presets[key]) })
  }

  const range = info ? Math.max(1, info.max_value - info.min_value) : 1
  const activePreset = info && wl ? (
    Object.entries({ default: info.default_window, ...info.presets })
      .find(([, w]) => Math.round(w.center) === Math.round(wl.center) && Math.round(w.width) === Math.round(wl.width))?.[0] || 'custom'
  ) : 'default'

  const upload = async (event) => {
    const files = Array.from(event.target.files || [])
    if (files.length === 0) return
    setUploading(true)
    setError('')
    setFlash('')
    const failed = []
    let relink = null // asked once per batch: null = not asked yet
    for (const [index, file] of files.entries()) {
      setProgress(`${index + 1} / ${files.length}`)
      try {
        await uploadDicom(patientId, file, imagingOrderId, relink === true)
      } catch (firstErr) {
        let err = firstErr
        if (err?.data?.code === 'patient_id_mismatch' && relink === null) {
          relink = window.confirm(
            `These DICOM files carry Patient ID "${err.data.dicom_patient_id}", not this patient's.\n\n` +
            'Attach them to this patient anyway? Their Patient ID will be replaced with this patient\'s MRN.',
          )
          if (relink) {
            try {
              await uploadDicom(patientId, file, imagingOrderId, true)
              continue
            } catch (retryErr) {
              err = retryErr
            }
          }
        }
        failed.push(`${file.name}: ${getErrorMessage(err, 'refused')}`)
      }
    }
    const done = files.length - failed.length
    if (done) setFlash(`${done} DICOM image${done === 1 ? '' : 's'} uploaded and validated.`)
    if (failed.length) {
      setError(`${failed.length} file(s) not uploaded. ${failed.slice(0, 3).join(' · ')}${failed.length > 3 ? ' …' : ''}`)
    }
    setUploading(false)
    setProgress('')
    event.target.value = ''
    await reload()
    if (done) onUploaded?.()
  }

  const uploadZip = async (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setUploading(true)
    setError('')
    setFlash('')
    setProgress('ZIP')
    let result = null
    try {
      try {
        result = await uploadDicomZip(patientId, file, imagingOrderId)
      } catch (err) {
        if (err?.data?.code !== 'patient_id_mismatch') throw err
        const relink = window.confirm(
          `These DICOM files carry Patient ID "${err.data.dicom_patient_id}", not this patient's.\n\n` +
          'Attach them to this patient anyway? Their Patient ID will be replaced with this patient\'s MRN.',
        )
        if (!relink) throw new Error('Upload cancelled: the Patient ID was not relinked.', { cause: err })
        result = await uploadDicomZip(patientId, file, imagingOrderId, true)
      }
      setFlash(result.detail)
      if (result.failed?.length) {
        const names = result.failed.slice(0, 3).map((f) => `${f.file.split('/').pop()}: ${f.error}`)
        setError(`${result.failed.length} file(s) in the zip skipped. ${names.join(' · ')}${result.failed.length > 3 ? ' …' : ''}`)
      }
    } catch (err) {
      setError(getErrorMessage(err, 'Could not upload the zip.'))
    } finally {
      setUploading(false)
      setProgress('')
    }
    await reload()
    if (result?.uploaded) onUploaded?.()
  }

  const removeInstance = async () => {
    if (!deleteTarget) return
    setDeleting(true)
    setError('')
    setFlash('')
    try {
      const response = await deleteDicomInstance(deleteTarget.instance_id)
      if (!response.ok) {
        const data = await response.json().catch(() => ({}))
        throw new Error(data.detail || 'Could not remove this DICOM instance.')
      }
      if (selected?.instance_id === deleteTarget.instance_id) selectInstance(null)
      setFlash('DICOM instance removed.')
      setDeleteTarget(null)
      await reload()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not remove this DICOM instance.'))
      setDeleteTarget(null)
      await reload().catch(() => {}) // show what the server holds now
    } finally {
      setDeleting(false)
    }
  }

  // Left-drag pans. Right-drag (or Shift + left-drag) adjusts window/level like
  // a PACS workstation: horizontal = width (contrast), vertical = center (brightness).
  const pointerDown = (event) => {
    const windowing = wl && (event.button === 2 || event.shiftKey)
    drag.current = windowing
      ? { mode: 'wl', x: event.clientX, y: event.clientY, start: wl }
      : { mode: 'pan', x: event.clientX - pan.x, y: event.clientY - pan.y }
    event.currentTarget.setPointerCapture(event.pointerId)
  }
  const pointerMove = (event) => {
    const current = drag.current
    if (!current) return
    if (current.mode === 'wl') {
      const step = range / 400
      setWl({
        center: current.start.center - (event.clientY - current.y) * step,
        width: Math.max(1, current.start.width + (event.clientX - current.x) * step),
      })
      return
    }
    setPan({ x: event.clientX - current.x, y: event.clientY - current.y })
  }
  const pointerUp = () => { drag.current = null }

  return (
    <Panel
      title="DICOM imaging"
      subtitle="Validated DICOM instances associated with this patient."
      action={can('imaging.manage') && (
        <>
          <input ref={inputRef} type="file" accept=".dcm,application/dicom" multiple hidden onChange={upload} />
          <input ref={zipInputRef} type="file" accept=".zip,application/zip,application/x-zip-compressed"
            hidden onChange={uploadZip} />
          <Button variant="primary" size="sm" disabled={uploading}
            onClick={() => inputRef.current?.click()}>
            {uploading ? (progress === 'ZIP' ? 'Uploading ZIP…' : `Uploading ${progress}…`) : 'Upload DICOM files'}
          </Button>
          <Button variant="secondary" size="sm" disabled={uploading}
            title="One .zip with the whole series (e.g. 200+ slices): much faster than single files"
            onClick={() => zipInputRef.current?.click()}>
            Upload ZIP
          </Button>
        </>
      )}
    >
      {flash && <Alert variant="success">{flash}</Alert>}
      {error && <Alert variant="error">{error}</Alert>}
      {studies === null ? <LoadingBlock label="Loading DICOM studies" /> : studies.length === 0 ? (
        <EmptyState icon={ScanIcon} title="No DICOM studies">
          No imaging instances have been uploaded for this patient.
        </EmptyState>
      ) : (
        <div className="dicom-layout">
          <div className="dicom-study-list">
            {studies.map((study) => (
              <div key={study.study_id} className="dicom-study">
                <strong>{study.modality || 'Unknown modality'} · {study.study_description || 'DICOM study'}</strong>
                <span>{study.study_date ? formatDate(`${study.study_date.slice(0,4)}-${study.study_date.slice(4,6)}-${study.study_date.slice(6,8)}`) : 'Date unavailable'}</span>
                {study.instances.map((instance) => (
                  <div className="dicom-instance-row" key={instance.instance_id}>
                    <button type="button"
                      className={selected?.instance_id === instance.instance_id ? 'dicom-instance is-active' : 'dicom-instance'}
                      onClick={() => choose(instance)}>
                      Instance {instance.instance_number || instance.instance_id}
                    </button>
                    {can('imaging.manage') && (
                      <button type="button" className="dicom-instance-remove" aria-label="Remove DICOM instance"
                        title="Remove DICOM instance" onClick={() => setDeleteTarget(instance)}>
                        ×
                      </button>
                    )}
                  </div>
                ))}
              </div>
            ))}
          </div>
          <div className="dicom-viewer">
            <div className="dicom-controls">
              <Button size="sm" variant="secondary" onClick={() => setZoom((value) => Math.min(4, value + 0.25))}>Zoom +</Button>
              <Button size="sm" variant="secondary" onClick={() => setZoom((value) => Math.max(0.25, value - 0.25))}>Zoom -</Button>
              <Button size="sm" variant="secondary" onClick={() => setRotation((value) => value - 90)}>Rotate left</Button>
              <Button size="sm" variant="secondary" onClick={() => setRotation((value) => value + 90)}>Rotate right</Button>
              <Button size="sm" variant="secondary" onClick={reset}>Reset</Button>
            </div>
            {selected && info && wl && (
              <div className="dicom-enhance" aria-label="Image enhancement">
                <label className="dicom-enhance__field">
                  <span>Window preset</span>
                  <select value={activePreset} onChange={(event) => applyPreset(event.target.value)}>
                    <option value="default">Default (from scan)</option>
                    {Object.keys(info.presets).map((key) => (
                      <option key={key} value={key}>
                        {PRESET_LABELS[key] || key} (W {info.presets[key].width} / L {info.presets[key].center})
                      </option>
                    ))}
                    {activePreset === 'custom' && <option value="custom" disabled>Custom</option>}
                  </select>
                </label>
                <label className="dicom-enhance__field">
                  <span>Level (center): {Math.round(wl.center)}</span>
                  <input type="range" min={Math.floor(info.min_value)} max={Math.ceil(info.max_value)} step="1"
                    value={wl.center}
                    onChange={(event) => setWl((value) => ({ ...value, center: Number(event.target.value) }))} />
                </label>
                <label className="dicom-enhance__field">
                  <span>Window (width): {Math.round(wl.width)}</span>
                  <input type="range" min="1" max={Math.ceil(range * 2)} step="1"
                    value={wl.width}
                    onChange={(event) => setWl((value) => ({ ...value, width: Number(event.target.value) }))} />
                </label>
                <label className="dicom-enhance__field">
                  <span>Filter</span>
                  <select value={enhance.filter}
                    onChange={(event) => setEnhance((value) => ({ ...value, filter: event.target.value }))}>
                    {Object.entries(info.filters).map(([key, label]) => (
                      <option key={key} value={key}>{label}</option>
                    ))}
                  </select>
                </label>
                <label className="dicom-enhance__field">
                  <span>Strength: {Math.round(enhance.strength * 100)}%</span>
                  <input type="range" min="0" max="1" step="0.05" value={enhance.strength}
                    disabled={enhance.filter === 'none'}
                    onChange={(event) => setEnhance((value) => ({ ...value, strength: Number(event.target.value) }))} />
                </label>
                <label className="dicom-enhance__check">
                  <input type="checkbox" checked={enhance.invert}
                    onChange={(event) => setEnhance((value) => ({ ...value, invert: event.target.checked }))} />
                  Invert
                </label>
                <Button size="sm" variant="secondary" onClick={resetEnhancement}>Reset enhancement</Button>
              </div>
            )}
            {selected && previewUrl ? (
              <div className="dicom-canvas" onPointerDown={pointerDown} onPointerMove={pointerMove}
                onPointerUp={pointerUp} onPointerCancel={pointerUp}
                onContextMenu={(event) => event.preventDefault()}>
                <img alt="DICOM preview" draggable={false}
                  src={previewUrl}
                  style={{ transform: `translate(${pan.x}px, ${pan.y}px) rotate(${rotation}deg) scale(${zoom})` }} />
                {wl && (
                  <div className="dicom-overlay">
                    W {Math.round(wl.width)} / L {Math.round(wl.center)}
                    {enhance.filter !== 'none' && ` · ${info?.filters?.[enhance.filter] || enhance.filter}`}
                    {rendering && ' · rendering…'}
                  </div>
                )}
                {wl && <div className="dicom-overlay dicom-overlay--hint">Right-drag or Shift+drag: window/level</div>}
              </div>
            ) : (
              <div className="dicom-canvas dicom-canvas--empty">Select an instance to view it.</div>
            )}
          </div>
        </div>
      )}
      <ConfirmDialog open={Boolean(deleteTarget)} title="Remove DICOM instance?" confirmLabel="Remove"
        tone="danger" busy={deleting} onConfirm={removeInstance} onCancel={() => setDeleteTarget(null)}>
        This DICOM instance will be permanently removed.
      </ConfirmDialog>
    </Panel>
  )
}

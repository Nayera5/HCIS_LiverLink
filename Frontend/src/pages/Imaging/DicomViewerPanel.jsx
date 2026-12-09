import { useEffect, useRef, useState } from 'react'
import { deleteDicomInstance, fetchDicomPreview, listDicomStudies, uploadDicom } from '../../api/imaging'
import { getErrorMessage } from '../../api/auth'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog, EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import Panel from '../../components/ui/Panel'
import { ScanIcon } from '../../components/ui/icons'
import { formatDate } from '../../utils/format'
import './Imaging.css'

export default function DicomViewerPanel({ patientId, imagingOrderId = null, onUploaded }) {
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
  const drag = useRef(null)
  const inputRef = useRef(null)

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

  useEffect(() => {
    if (!selected) {
      setPreviewUrl('')
      return
    }
    let active = true
    let objectUrl = ''
    setError('')
    fetchDicomPreview(selected.instance_id)
      .then((blob) => {
        if (!active) return
        objectUrl = URL.createObjectURL(blob)
        setPreviewUrl(objectUrl)
      })
      .catch((err) => {
        if (active) setError(getErrorMessage(err, 'Could not render this DICOM image.'))
      })
    return () => {
      active = false
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [selected])

  const reset = () => {
    setZoom(1)
    setRotation(0)
    setPan({ x: 0, y: 0 })
  }

  const choose = (instance) => {
    setSelected(instance)
    reset()
  }

  // A CT series is hundreds of files: they are sent one by one; a refused file does not stop the others.
  const upload = async (event) => {
    const files = Array.from(event.target.files || [])
    if (files.length === 0) return
    setUploading(true)
    setError('')
    setFlash('')
    const failed = []
    for (const [index, file] of files.entries()) {
      setProgress(`${index + 1} / ${files.length}`)
      try {
        await uploadDicom(patientId, file, imagingOrderId)
      } catch (err) {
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

  const removeInstance = async () => {
    if (!deleteTarget) return
    setDeleting(true)
    setError('')
    setFlash('')
    try {
      const response = await deleteDicomInstance(deleteTarget.instance_id)
      if (!response.ok) throw new Error('Could not remove this DICOM instance.')
      if (selected?.instance_id === deleteTarget.instance_id) setSelected(null)
      setFlash('DICOM instance removed.')
      setDeleteTarget(null)
      await reload()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not remove this DICOM instance.'))
    } finally {
      setDeleting(false)
    }
  }

  const pointerDown = (event) => {
    drag.current = { x: event.clientX - pan.x, y: event.clientY - pan.y }
    event.currentTarget.setPointerCapture(event.pointerId)
  }
  const pointerMove = (event) => {
    if (!drag.current) return
    setPan({ x: event.clientX - drag.current.x, y: event.clientY - drag.current.y })
  }
  const pointerUp = () => { drag.current = null }

  return (
    <Panel
      title="DICOM imaging"
      subtitle="Validated DICOM instances associated with this patient."
      action={can('imaging.manage') && (
        <>
          <input ref={inputRef} type="file" accept=".dcm,application/dicom" multiple hidden onChange={upload} />
          <Button variant="primary" size="sm" disabled={uploading}
            onClick={() => inputRef.current?.click()}>
            {uploading ? `Uploading ${progress}…` : 'Upload DICOM files'}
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
            {selected && previewUrl ? (
              <div className="dicom-canvas" onPointerDown={pointerDown} onPointerMove={pointerMove}
                onPointerUp={pointerUp} onPointerCancel={pointerUp}>
                <img alt="DICOM preview"
                  src={previewUrl}
                  style={{ transform: `translate(${pan.x}px, ${pan.y}px) rotate(${rotation}deg) scale(${zoom})` }} />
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

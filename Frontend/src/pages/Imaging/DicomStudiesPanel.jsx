// DICOM studies of a patient (Patient page) or of one imaging order (Imaging Order page): upload DICOM files or a
// ZIP, list the uploaded studies with a summary, and open each study in the DICOM viewer page
// (/imaging/studies/:studyId/viewer), where all viewing and image tools live. No image is shown here.
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { deleteDicomInstance, listDicomStudies, uploadDicom, uploadDicomZip } from '../../api/imaging'
import { getErrorMessage } from '../../api/auth'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog, EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import Panel from '../../components/ui/Panel'
import { EyeIcon, ScanIcon } from '../../components/ui/icons'
import { formatDate } from '../../utils/format'
import { plural, studyIsoDate, studySummary, studyTitle, viewerPath } from './dicomStudies'
import './Imaging.css'

export default function DicomStudiesPanel({ patientId, imagingOrderId = null, onUploaded = null }) {
  const { can } = useAuth()
  const manage = can('imaging.manage')
  const location = useLocation()
  const [studies, setStudies] = useState(null)
  const [error, setError] = useState('')
  const [flash, setFlash] = useState('')
  const [uploading, setUploading] = useState(false)
  const [progress, setProgress] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const inputRef = useRef(null)
  const zipInputRef = useRef(null)

  // On an imaging order page, only the studies linked to that order.
  const fetchStudies = () => listDicomStudies(patientId, { imagingOrderId })

  /** Reloads the list after an upload or a delete; returns the rows (or null when loading failed). */
  const reload = async () => {
    setError('')
    try {
      const rows = await fetchStudies()
      setStudies(rows)
      return rows
    } catch (err) {
      setError(getErrorMessage(err, 'Could not load DICOM studies.'))
      return null
    }
  }

  useEffect(() => {
    let active = true
    listDicomStudies(patientId, { imagingOrderId })
      .then((rows) => active && setStudies(rows))
      .catch((err) => active && setError(getErrorMessage(err, 'Could not load DICOM studies.')))
    return () => { active = false }
  }, [patientId, imagingOrderId])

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

  // Removes every image of the study through the existing per-image endpoint (same permission checks).
  // The server deletes the emptied study unless an AI analysis or a radiology report still refers to it.
  const removeStudy = async () => {
    const study = deleteTarget
    if (!study) return
    const ids = study.instances.map((item) => item.instance_id)
    setDeleting(true)
    setError('')
    setFlash('')
    let removed = 0
    let failure = ''
    for (const [index, id] of ids.entries()) {
      setProgress(`${index + 1} / ${ids.length}`)
      try {
        const response = await deleteDicomInstance(id)
        if (!response.ok) {
          const data = await response.json().catch(() => ({}))
          failure = data.detail || `The server refused (status ${response.status}).`
          break
        }
        removed += 1
      } catch (err) {
        failure = getErrorMessage(err, 'The request failed.')
        break
      }
    }
    setDeleteTarget(null)
    setProgress('')
    const rows = await reload()
    if (failure) {
      setError(`${removed} of ${plural(ids.length, 'image')} removed; stopped: ${failure}`)
    } else if (rows?.some((row) => row.study_id === study.study_id)) {
      setFlash(`All ${plural(ids.length, 'image')} removed. The study record is kept because an AI analysis or a radiology report refers to it.`)
    } else {
      setFlash(`Study removed (${plural(ids.length, 'image')}).`)
    }
    setDeleting(false)
  }

  const busy = uploading || deleting
  const deleteSummary = deleteTarget ? studySummary(deleteTarget) : null

  return (
    <Panel
      title="DICOM studies"
      subtitle={imagingOrderId
        ? 'DICOM studies of this imaging order. Open a study to view its series and images.'
        : 'DICOM studies of this patient. Open a study to view its series and images.'}
      action={manage && (
        <>
          <input ref={inputRef} type="file" accept=".dcm,application/dicom" multiple hidden onChange={upload} />
          <input ref={zipInputRef} type="file" accept=".zip,application/zip,application/x-zip-compressed"
            hidden onChange={uploadZip} />
          <Button variant="primary" size="sm" disabled={busy}
            onClick={() => inputRef.current?.click()}>
            {uploading ? (progress === 'ZIP' ? 'Uploading ZIP…' : `Uploading ${progress}…`) : 'Upload DICOM files'}
          </Button>
          <Button variant="secondary" size="sm" disabled={busy}
            title="One .zip with the whole series (e.g. 200+ slices): much faster than single files"
            onClick={() => zipInputRef.current?.click()}>
            Upload ZIP
          </Button>
        </>
      )}
    >
      {flash && <Alert variant="success">{flash}</Alert>}
      {error && <Alert variant="error">{error}</Alert>}
      {studies === null ? (!error && <LoadingBlock label="Loading DICOM studies" />) : studies.length === 0 ? (
        <EmptyState icon={ScanIcon} title="No DICOM studies">
          {imagingOrderId
            ? 'No DICOM images have been uploaded for this imaging order.'
            : 'No DICOM images have been uploaded for this patient.'}
        </EmptyState>
      ) : (
        <ul className="dicom-study-list">
          {studies.map((study) => {
            const { seriesCount, imageCount } = studySummary(study)
            const date = studyIsoDate(study)
            const title = studyTitle(study)
            return (
              <li key={study.study_id} className="dicom-study">
                <div>
                  <h3 className="dicom-study__title">{study.modality || 'Unknown modality'} · {title}</h3>
                  <dl className="dicom-study__facts">
                    <div><dt>Date</dt><dd>{date ? formatDate(date) : 'Unknown'}</dd></div>
                    <div><dt>Series</dt><dd>{seriesCount}</dd></div>
                    <div><dt>Images</dt><dd>{imageCount}</dd></div>
                    {!imagingOrderId && study.imaging_order && (
                      <div><dt>Order</dt><dd>#{study.imaging_order}</dd></div>
                    )}
                  </dl>
                </div>
                <div className="dicom-study__actions">
                  <Button as={Link} size="sm" variant="outline" icon={EyeIcon}
                    to={viewerPath(study.study_id)}
                    state={{
                      from: `${location.pathname}${location.search}`,
                      backgroundLocation: location,
                      label: 'Back',
                    }}
                    aria-label={`Open ${title} in the DICOM viewer`}>
                    Open viewer
                  </Button>
                  {manage && imageCount > 0 && (
                    <Button size="sm" variant="secondary" disabled={busy} onClick={() => setDeleteTarget(study)}
                      aria-label={`Delete ${title}`}>
                      {deleting && deleteTarget?.study_id === study.study_id ? `Deleting ${progress}…` : 'Delete study'}
                    </Button>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      )}
      <ConfirmDialog open={Boolean(deleteTarget)} title="Delete DICOM study?" confirmLabel="Delete study"
        tone="danger" busy={deleting} onConfirm={removeStudy} onCancel={() => !deleting && setDeleteTarget(null)}>
        {deleteSummary && (
          <>
            All {plural(deleteSummary.imageCount, 'image')} of this study
            ({plural(deleteSummary.seriesCount, 'series', 'series')}) will be permanently removed.
          </>
        )}
      </ConfirmDialog>
    </Panel>
  )
}

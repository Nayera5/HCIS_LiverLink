// Annotations, measurements and notes of the stack viewer (right panel):
// - Tools: the left-button annotation tool (Length, ROIs, Angle, Probe, Arrow + text, ...).
// - Measurements: everything drawn on this series, with its value; jump to its slice or delete it.
// - Note: title + clinical note, saved with the drawings and an annotated image of the current slice. "Add to
//   patient record" also files that image (with patient, measurements and note) as an EMR document.
// - Saved: the series' saved annotation sets: open again in the viewer, add to the record, view, delete.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { eventTarget } from '@cornerstonejs/core'
import { Enums as ToolEnums } from '@cornerstonejs/tools'
import {
  addDicomAnnotationToRecord, deleteDicomAnnotation, fetchDicomAnnotationSnapshot, listDicomAnnotations,
  saveDicomAnnotation, updateDicomAnnotation,
} from '../../api/imaging'
import { getErrorMessage } from '../../api/auth'
import { formatDateTime } from '../../utils/format'
import {
  ANNOTATION_TOOLS, HISTORY_EVENTS, annotationPlace, canRedo, canUndo, captureViewport, clearHistory, deleteAnnotations,
  describeAnnotation, measurementSummary, redo, removeAnnotations, restoreAnnotations, serializeAnnotations,
  seriesAnnotations, toolLabel, undo,
} from '../../viewer/annotations'

const ANNOTATION_EVENTS = [
  ToolEnums.Events.ANNOTATION_ADDED, ToolEnums.Events.ANNOTATION_COMPLETED, ToolEnums.Events.ANNOTATION_MODIFIED, ToolEnums.Events.ANNOTATION_REMOVED,
]
const EMPTY_FORM = { title: '', note: '', addToRecord: false }

/**
 * Shared by the stack viewer and the MPR workstation (both show the same series' annotations: one global state).
 * `slices`: [{ imageId, instanceId, label }] of the series in display order.
 * `keyImage`: { imageId, instanceId, label } the image saved with the annotation (captured from `getElement()`).
 * `tool` / `onChooseTool(key | null)`: the left-button annotation tool (null: back to the viewing tool).
 * `onGoTo(annotation)`: show the slice / view of an annotation. `active`: this viewer is the one on screen.
 */
export default function AnnotationPanel({
  study, series, getElement, slices, keyImage, ready, disabled, active = true, tool, onChooseTool, onGoTo, onRender,
}) {
  const [version, setVersion] = useState(0)
  const [saved, setSaved] = useState([])
  const [listState, setListState] = useState({ loading: true, error: '', forbidden: false })
  const [form, setForm] = useState(EMPTY_FORM)
  const [editing, setEditing] = useState(null) // the saved set opened in the viewer, if any
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState({ tone: '', text: '' })
  const studyId = study?.study_id
  const seriesUid = series.series_instance_uid
  const imageIds = slices.map((s) => s.imageId)
  const bySlice = useMemo(() => Object.fromEntries(slices.map((s, k) => [s.imageId, { ...s, index: k }])), [slices])
  const byInstance = Object.fromEntries(slices.map((s) => [s.instanceId, s.imageId]))

  // --- Re-read the drawn annotations whenever one is added, changed or removed (once per frame at most).
  useEffect(() => {
    let frame = 0
    const onChange = (event) => {
      const imageId = event.detail?.annotation?.metadata?.referencedImageId
      if (imageId && !bySlice[imageId]) return // another series
      if (event.type !== ToolEnums.Events.ANNOTATION_MODIFIED || event.detail?.changeType !== 'StatsUpdated') setDirty(true)
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => setVersion((v) => v + 1))
    }
    const onHistory = () => {
      setDirty(true)
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => setVersion((v) => v + 1))
    }
    ANNOTATION_EVENTS.forEach((name) => eventTarget.addEventListener(name, onChange))
    HISTORY_EVENTS.forEach((name) => eventTarget.addEventListener(name, onHistory))
    return () => {
      cancelAnimationFrame(frame)
      ANNOTATION_EVENTS.forEach((name) => eventTarget.removeEventListener(name, onChange))
      HISTORY_EVENTS.forEach((name) => eventTarget.removeEventListener(name, onHistory))
    }
  }, [bySlice])

  // --- This series' drawings are removed when the viewer leaves it (they are kept only when saved).
  const imageIdsKey = imageIds.join('|')
  useEffect(() => () => {
    removeAnnotations(seriesAnnotations(imageIdsKey.split('|')))
    clearHistory()
  }, [imageIdsKey])

  const reload = useCallback(() => {
    if (!studyId) return Promise.resolve()
    return listDicomAnnotations(studyId, seriesUid)
      .then((rows) => {
        setSaved(rows || [])
        setListState({ loading: false, error: '', forbidden: false })
      })
      .catch((error) => setListState({
        loading: false, forbidden: error?.status === 403,
        error: error?.status === 403 ? '' : getErrorMessage(error, 'Saved annotations could not be loaded.'),
      }))
  }, [studyId, seriesUid])
  // Reloaded when this viewer is shown again: the other viewing mode may have saved meanwhile.
  useEffect(() => { if (active) reload() }, [reload, active])

  const drawn = version >= 0 ? seriesAnnotations(imageIds) : []
  const placeOf = (item) => annotationPlace(item, bySlice[item.metadata?.referencedImageId]?.label, series.slice_normal)
  const canFile = Boolean(study?.patient)
  const say = (text, tone = 'ok') => setMessage({ text, tone })

  const remove = (items) => {
    deleteAnnotations(items, getElement()) // one undoable step
    onRender()
    setVersion((v) => v + 1)
    setDirty(true)
  }
  const clearAll = () => {
    const removed = drawn.length
    remove(drawn)
    say(`Removed ${removed} annotation${removed === 1 ? '' : 's'}. Undo (Ctrl+Z) brings them back.`)
  }
  const step = useCallback((back) => {
    if (back ? !canUndo() : !canRedo()) return
    if (back) undo()
    else redo()
    onRender()
    setVersion((v) => v + 1)
  }, [onRender])

  // --- Ctrl+Z: undo · Ctrl+Y / Ctrl+Shift+Z: redo (while this viewer is shown; not while typing a note).
  useEffect(() => {
    if (!active) return undefined
    const onKey = (event) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return
      if (event.target.closest?.('input, textarea, select, [contenteditable="true"]')) return
      const key = event.key.toLowerCase()
      if (key === 'z' || key === 'y') {
        event.preventDefault()
        step(key === 'z' && !event.shiftKey)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, step])

  const save = async (asNew = false) => {
    if (!form.title.trim()) {
      say('Enter a title for this annotation.', 'error')
      return
    }
    setBusy('save')
    setMessage({ tone: '', text: '' })
    try {
      const snapshot = await captureViewport(getElement())
      const data = {
        title: form.title.trim(), note: form.note, instance: keyImage?.instanceId, series_instance_uid: seriesUid,
        annotations: serializeAnnotations(drawn, (imageId) => bySlice[imageId]?.instanceId),
        measurements: measurementSummary(drawn, placeOf), snapshot, add_to_record: form.addToRecord && canFile,
      }
      const update = editing && !asNew && editing.can_edit
      const result = update ? await updateDicomAnnotation(editing.annotation_id, data) : await saveDicomAnnotation(studyId, data)
      setEditing(result)
      setForm((f) => ({ ...f, addToRecord: false }))
      setDirty(false)
      say(`${update ? 'Updated' : 'Saved'} "${result.title}"${result.document && data.add_to_record ? ' and added to the patient record' : ''}.`)
      await reload()
    } catch (error) {
      say(getErrorMessage(error, error?.message || 'The annotation could not be saved.'), 'error')
    } finally {
      setBusy('')
    }
  }

  const open = (item) => {
    if (dirty && drawn.length && !window.confirm('Replace the annotations drawn now with the saved ones?')) return
    removeAnnotations(drawn)
    clearHistory() // undo must not mix the opened set with what was drawn before
    const restored = restoreAnnotations(item.annotations, (id) => byInstance[id], getElement())
    const count = restored.length
    setEditing(item)
    setForm({ title: item.title, note: item.note || '', addToRecord: false })
    setDirty(false)
    if (restored.length) onGoTo(restored[0])
    onRender()
    setVersion((v) => v + 1)
    say(count ? `Opened "${item.title}" (${count} annotation${count === 1 ? '' : 's'}).` : `Opened "${item.title}" (note only).`)
  }

  const fileInRecord = async (item) => {
    setBusy(`record-${item.annotation_id}`)
    try {
      const result = await addDicomAnnotationToRecord(item.annotation_id)
      if (editing?.annotation_id === result.annotation_id) setEditing(result)
      say(`"${item.title}" was added to the patient record (Documents › Annotated image).`)
      await reload()
    } catch (error) {
      say(getErrorMessage(error, 'It could not be added to the patient record.'), 'error')
    } finally {
      setBusy('')
    }
  }

  const removeSaved = async (item) => {
    const filed = item.document ? ' The copy already in the patient record is kept.' : ''
    if (!window.confirm(`Delete the saved annotation "${item.title}"?${filed}`)) return
    setBusy(`delete-${item.annotation_id}`)
    try {
      await deleteDicomAnnotation(item.annotation_id)
      if (editing?.annotation_id === item.annotation_id) setEditing(null)
      await reload()
    } catch (error) {
      say(getErrorMessage(error, 'The annotation could not be deleted.'), 'error')
    } finally {
      setBusy('')
    }
  }

  const viewImage = async (item) => {
    const popup = window.open('', '_blank')
    try {
      const blob = await fetchDicomAnnotationSnapshot(item.annotation_id)
      const url = URL.createObjectURL(blob)
      if (popup) popup.location.href = url
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
    } catch (error) {
      popup?.close()
      say(error.message, 'error')
    }
  }

  const newAnnotation = () => {
    setEditing(null)
    setForm({ ...EMPTY_FORM, title: keyImage?.label ? `Finding · ${keyImage.label}` : '' })
  }

  const off = disabled || !ready

  return (
    <>
      <section className="dv-section">
        <h3 className="dv-section__title">Annotate &amp; measure</h3>
        <div className="dv-tools-grid" role="group" aria-label="Annotation tools (left mouse button)">
          {ANNOTATION_TOOLS.map((t) => (
            <button key={t.key} type="button" className={`dv-tool dv-tool--chip${tool === t.key ? ' is-active' : ''}`}
              disabled={off} aria-pressed={tool === t.key} title={`${t.hint}${tool === t.key ? ' · click again to stop' : ''}`}
              onClick={() => onChooseTool(tool === t.key ? null : t.key)}>{t.label}</button>
          ))}
        </div>
        <p className="dv-note">
          {disabled
            ? 'Annotation tools work on the original image: choose "Show original image" first.'
            : tool
              ? 'Draw with the left button. Drag a handle to adjust; select one and press Delete to remove it.'
              : 'Choose a tool, then draw on the image with the left button.'}
        </p>
      </section>

      <section className="dv-section">
        <h3 className="dv-section__title">
          Measurements <span className="dv-count">{drawn.length}</span>
          <span className="dv-section__action dv-actions">
            <button type="button" className="dv-link" disabled={off || !canUndo()} title="Undo (Ctrl+Z)"
              onClick={() => step(true)}>Undo</button>
            <button type="button" className="dv-link" disabled={off || !canRedo()} title="Redo (Ctrl+Y)"
              onClick={() => step(false)}>Redo</button>
            {drawn.length > 0 && <button type="button" className="dv-link" onClick={clearAll}>Clear all</button>}
          </span>
        </h3>
        {drawn.length === 0 ? (
          <p className="dv-note">Nothing drawn on this series yet.</p>
        ) : (
          <ul className="dv-measure-list">
            {drawn.map((item) => {
              const place = placeOf(item)
              const here = keyImage?.imageId && item.metadata.referencedImageId === keyImage.imageId && place === keyImage.label
              return (
                <li key={item.annotationUID} className={here ? 'is-current' : ''}>
                  <button type="button" className="dv-measure" title={`Go to ${place}`} onClick={() => onGoTo(item)}>
                    <span className="dv-measure__tool">{toolLabel(item)} · {place}</span>
                    <span className="dv-measure__value">{describeAnnotation(item)}</span>
                  </button>
                  <button type="button" className="dv-pane__btn" aria-label={`Delete ${toolLabel(item)}`} title="Delete"
                    onClick={() => remove([item])}>×</button>
                </li>
              )
            })}
          </ul>
        )}
      </section>

      {listState.forbidden ? (
        <section className="dv-section">
          <p className="dv-note">Saving notes and annotations is available to clinical staff.</p>
        </section>
      ) : (
        <>
          <section className="dv-section">
            <h3 className="dv-section__title">
              {editing ? 'Saved annotation' : 'New annotation'}
              {editing && <button type="button" className="dv-link dv-section__action" onClick={newAnnotation}>New</button>}
            </h3>
            {editing && !editing.can_edit && (
              <p className="dv-note">Saved by {editing.created_by_name}: saving creates your own copy.</p>
            )}
            <label className="dv-field">
              <span>Title</span>
              <input type="text" maxLength={255} value={form.title} placeholder="e.g. Segment VII lesion"
                onChange={(event) => setForm((f) => ({ ...f, title: event.target.value }))} />
            </label>
            <label className="dv-field">
              <span>Note</span>
              <textarea rows={4} maxLength={20000} value={form.note} placeholder="Findings, impression, follow-up…"
                onChange={(event) => setForm((f) => ({ ...f, note: event.target.value }))} />
            </label>
            <label className="dv-check" title={canFile ? '' : 'This study is not linked to a patient.'}>
              <input type="checkbox" checked={form.addToRecord && canFile} disabled={!canFile}
                onChange={(event) => setForm((f) => ({ ...f, addToRecord: event.target.checked }))} />
              Add the annotated image to the patient record
            </label>
            <div className="dv-actions">
              <button type="button" className="dv-btn dv-btn--primary" disabled={off || Boolean(busy)} onClick={() => save(false)}>
                {busy === 'save' ? 'Saving…' : editing?.can_edit ? 'Update' : 'Save'}
              </button>
              {editing?.can_edit && (
                <button type="button" className="dv-btn" disabled={off || Boolean(busy)} onClick={() => save(true)}>Save as new</button>
              )}
            </div>
            <p className="dv-note">
              Saves every annotation on this series and an image of {keyImage?.label || 'the current view'} as shown now
              (window, zoom and drawings){dirty ? ' · unsaved changes' : ''}.
            </p>
            {message.text && (
              <p className={`dv-message${message.tone === 'error' ? ' dv-message--error' : ''}`} role={message.tone === 'error' ? 'alert' : 'status'}>
                {message.text}
              </p>
            )}
          </section>

          <section className="dv-section">
            <h3 className="dv-section__title">Saved for this series <span className="dv-count">{saved.length}</span></h3>
            {listState.loading && <p className="dv-note">Loading…</p>}
            {listState.error && <p className="dv-message dv-message--error" role="alert">{listState.error}</p>}
            {!listState.loading && !listState.error && saved.length === 0 && <p className="dv-note">No saved annotations yet.</p>}
            <ul className="dv-saved-list">
              {saved.map((item) => (
                <li key={item.annotation_id} className={editing?.annotation_id === item.annotation_id ? 'is-active' : ''}>
                  <div className="dv-saved__head">
                    <strong>{item.title}</strong>
                    {item.document && (
                      <span className={`dv-card__flag${item.record_outdated ? '' : ' dv-card__flag--ok'}`}
                        title={item.record_outdated ? 'Changed after it was added to the record' : item.document_title}>
                        {item.record_outdated ? 'Record copy outdated' : 'In record'}
                      </span>
                    )}
                  </div>
                  <span className="dv-saved__meta">
                    {item.created_by_name} · {formatDateTime(item.updated_at)}
                    {item.instance_number ? ` · image ${item.instance_number}` : ''}
                    {` · ${item.measurements.length} measurement${item.measurements.length === 1 ? '' : 's'}`}
                  </span>
                  {item.note && <p className="dv-saved__note">{item.note}</p>}
                  <div className="dv-actions">
                    <button type="button" className="dv-link" disabled={off} onClick={() => open(item)}>Open</button>
                    {item.has_snapshot && <button type="button" className="dv-link" onClick={() => viewImage(item)}>Image</button>}
                    {canFile && item.has_snapshot && (!item.document || item.record_outdated) && (
                      <button type="button" className="dv-link" disabled={Boolean(busy)} onClick={() => fileInRecord(item)}>
                        {busy === `record-${item.annotation_id}` ? 'Adding…' : item.document ? 'Update record' : 'Add to record'}
                      </button>
                    )}
                    {item.can_edit && (
                      <button type="button" className="dv-link dv-link--danger" disabled={Boolean(busy)}
                        onClick={() => removeSaved(item)}>Delete</button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </>
  )
}

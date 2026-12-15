import { useCallback, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { getErrorMessage } from '../../api/auth'
import { listAppointments, listDoctors } from '../../api/scheduling'
import { useAuth } from '../../auth/authContext'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { LoadingBlock, Pagination } from '../../components/ui/Feedback'
import PageHeader from '../../components/ui/PageHeader'
import Panel from '../../components/ui/Panel'
import SelectField from '../../components/ui/SelectField'
import TextField from '../../components/ui/TextField'
import { SearchIcon } from '../../components/ui/icons'
import { useApi } from '../../hooks/useApi'
import { AppointmentTable } from './appointmentParts'
import './Appointments.css'
import {
  APPOINTMENT_STATUS, addDays, calendarDays, calendarRange, dateKey, doctorLabel, findMyStaffId, formatDayShort, formatDayTitle, groupByDay,
  replaceRow,
} from './appointmentRules'

const PAGE_SIZE = 20

/**
 * Staff appointment calendar (appointments.view): day or week view, per doctor or for everyone.
 * `?patient=<id>` shows one patient's calendar (link from the patient profile).
 * Row actions depend on the user: coordinator checks in, the doctor completes, and so on.
 */
export default function AppointmentsPage() {
  const { can } = useAuth()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const { data: doctorRows, error: doctorsError, loading: doctorsLoading } = useApi(listDoctors)
  const doctors = doctorRows || []
  const myStaffId = findMyStaffId(doctors)

  const viewParam = params.get('view')
  const view = viewParam === 'all' ? 'all' : viewParam === 'week' ? 'week' : 'day'
  const date = params.get('date') || dateKey()
  const patient = params.get('patient') || ''
  const status = params.get('status') || ''
  const search = params.get('search') || ''
  const page = Number(params.get('page')) || 1
  const [searchText, setSearchText] = useState(search)
  const isDoctor = can('schedules.manage_own') && !can('schedules.manage_all')
  // Doctors are always limited to their own appointments; other staff may choose a doctor.
  const staffParam = params.get('staff')
  const staff = isDoctor
    ? (myStaffId ? String(myStaffId) : '')
    : staffParam === null ? (myStaffId ? String(myStaffId) : '') : staffParam === 'all' ? '' : staffParam

  const update = (changes) => {
    const next = new URLSearchParams(params)
    Object.entries(changes).forEach(([key, value]) => (value === '' ? next.delete(key) : next.set(key, value)))
    if (!('page' in changes)) next.delete('page') // any other change starts again at page 1
    setParams(next, { replace: true })
  }

  const loader = useCallback(
    () => (isDoctor && !myStaffId
      ? Promise.resolve(null)
      // The "All" list can be long: it is paginated. Day and week are short and come whole.
      : listAppointments({
        ...calendarRange(view, date), staff, patient, status, search,
        ...(view === 'all' ? { page, page_size: PAGE_SIZE } : {}),
      })),
    [view, date, staff, patient, status, search, page, isDoctor, myStaffId],
  )
  const { data: loaded, error, loading, setData: setLoaded } = useApi(loader)
  const paged = view === 'all' && loaded && !Array.isArray(loaded)
  const data = paged ? loaded.results : loaded
  const setData = (rows) => setLoaded(paged ? { ...loaded, results: rows } : rows)
  const filtered = Boolean(status || search)
  const [flash] = useState(location.state?.flash || '')
  const who = { can, myStaffId }
  const days = view === 'all'
    ? [...new Set((data || []).map((appointment) => dateKey(appointment.start_time)))].sort()
    : calendarDays(view, date)
  const groupedDays = groupByDay(data || [], days)
  const groups = view === 'week' ? groupedDays.filter((group) => group.items.length > 0) : groupedDays
  const step = view === 'week' ? 7 : 1
  const emptyText = filtered ? 'No appointments match the search.' : 'No appointments.'
  const patientName = data?.[0]?.patient_name

  return (
    <>
      <PageHeader eyebrow="Scheduling" title="Appointments"
        actions={can('appointments.book_any') && (
          <Button as={Link} to="/appointments/new" state={patient ? { patientId: patient, patientName } : undefined}>
            Book appointment
          </Button>
        )} />
      {flash && <Alert variant="success" className="form-alert">{flash}</Alert>}
      {patient && (
        <Alert variant="info" className="form-alert">
          Showing the appointments of {patientName || 'the selected patient'}.{' '}
          <Button variant="link" size="sm" onClick={() => update({ patient: '' })}>Show all patients</Button>
        </Alert>
      )}
      {doctorsError && <Alert variant="error">{getErrorMessage(doctorsError, 'Could not load doctor details.')}</Alert>}

      <div className="appt-toolbar">
        <div className="segmented" role="group" aria-label="Calendar view">
          {['day', 'week', 'all'].map((v) => (
            <button key={v} type="button" className={`segmented__item ${view === v ? 'is-active' : ''}`}
              aria-pressed={view === v} onClick={() => update({ view: v === 'day' ? '' : v })}>
              {v === 'day' ? 'Day' : v === 'week' ? 'Week' : 'All'}
            </button>
          ))}
        </div>
        {view !== 'all' && (
          <div className="appt-toolbar__nav">
            <Button variant="secondary" size="sm" onClick={() => update({ date: addDays(date, -step) })}>Previous</Button>
            {view === 'day' && (
              <Button variant="secondary" size="sm" onClick={() => update({ date: '' })}>Today</Button>
            )}
            <Button variant="secondary" size="sm" onClick={() => update({ date: addDays(date, step) })}>Next</Button>
            {view === 'day' && (
              <input type="date" className="field__input appt-date" aria-label="Go to date" value={date}
                onChange={(e) => update({ date: e.target.value })} />
            )}
          </div>
        )}
      </div>

      <Panel flush className="appt-filters">
        <form className="filter-bar filter-bar--appointments" role="search"
          onSubmit={(event) => {
            event.preventDefault()
            update({ search: searchText.trim() })
          }}>
          <TextField className="filter-bar__search" label="Search" name="search"
            placeholder="Patient name or MRN" value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            endAdornment={
              <button type="submit" className="field__icon-button" aria-label="Search appointments">
                <SearchIcon size={18} />
              </button>
            } />
          <SelectField label="Status" placeholder="All statuses" value={status}
            options={Object.entries(APPOINTMENT_STATUS).map(([value, { label }]) => ({ value, label }))}
            onChange={(event) => update({ status: event.target.value })} />
          {!isDoctor && (
            <SelectField label="Doctor" placeholder="All doctors" value={staff}
              onChange={(e) => update({ staff: e.target.value || 'all' })}
              options={doctors.map((d) => ({ value: String(d.staff_id), label: doctorLabel(d) }))} />
          )}
          {filtered && (
            <Button variant="link" className="filter-bar__clear" onClick={() => {
              setSearchText('')
              update({ status: '', search: '' })
            }}>
              Clear filters
            </Button>
          )}
        </form>
      </Panel>

      <p className="appt-range">
        {view === 'all' ? 'All appointments' : view === 'day' ? formatDayTitle(date) : `${formatDayShort(days[0])} – ${formatDayShort(days[6])}`}
      </p>

      {isDoctor && !myStaffId && !doctorsLoading && !doctorsError && (
        <Alert variant="error">Could not identify your doctor profile, so appointments were not loaded.</Alert>
      )}
      {error && <Alert variant="error">{getErrorMessage(error, 'Could not load appointments.')}</Alert>}
      {loading && !data ? <LoadingBlock label="Loading appointments" /> : (
        <div className="content-stack">
          {view === 'all' && data && groups.length === 0 && !(isDoctor && !myStaffId) && (
            <Panel title="All appointments"><p className="muted-text">{emptyText}</p></Panel>
          )}
          {view === 'week' && data && groups.length === 0 && !(isDoctor && !myStaffId) && (
            <Panel title="Appointments"><p className="muted-text">{filtered ? emptyText : 'No appointments this week.'}</p></Panel>
          )}
          {groups.map((group) => (
            <Panel key={group.date} title={view === 'day' ? 'Schedule' : formatDayTitle(group.date)}
              subtitle={`${group.items.length} appointment${group.items.length === 1 ? '' : 's'}`}
              flush={group.items.length > 0}>
              {group.items.length ? (
                <AppointmentTable appointments={group.items} who={who} patientLink={can('patients.view')}
                  onChanged={(updated) => setData(replaceRow(data, updated))} />
              ) : (
                <p className="muted-text">{emptyText}</p>
              )}
            </Panel>
          ))}
          {paged && (
            <Pagination page={page} pageSize={PAGE_SIZE} count={loaded.count}
              onPageChange={(next) => update({ page: String(next) })} />
          )}
        </div>
      )}
    </>
  )
}

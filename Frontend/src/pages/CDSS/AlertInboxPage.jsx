// Clinical alert inbox (module 10). Default view: alerts that need attention. Refreshes every 60 seconds.
import { useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { getErrorMessage } from '../../api/auth'
import { listAlerts } from '../../api/cdss'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { EmptyState, LoadingBlock, Pagination } from '../../components/ui/Feedback'
import { CheckCircleIcon } from '../../components/ui/icons'
import PageHeader from '../../components/ui/PageHeader'
import Panel from '../../components/ui/Panel'
import SelectField from '../../components/ui/SelectField'
import { useApi } from '../../hooks/useApi'
import { usePolling } from '../../hooks/usePolling'
import '../Users/Users.css'
import { AlertTable, Disclaimer } from './cdssParts'
import { ALERT_STATUS_OPTIONS, ALERT_TYPE_OPTIONS, SEVERITY_OPTIONS } from './cdssDisplay'
import './CDSS.css'

const PAGE_SIZE = 20
const FILTER_KEYS = ['status', 'severity', 'alert_type', 'patient', 'page']
const POLL_MS = 60_000

export default function AlertInboxPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const filters = Object.fromEntries(FILTER_KEYS.map((key) => [key, searchParams.get(key) || '']))
  const page = Number(filters.page) || 1

  const query = searchParams.toString()
  const loader = useCallback(
    () => listAlerts({ ...Object.fromEntries(new URLSearchParams(query)), page_size: PAGE_SIZE }),
    [query],
  )
  const { data, error, loading, reload } = useApi(loader)
  usePolling(reload, POLL_MS)

  const update = (changes) => {
    const next = new URLSearchParams(searchParams)
    Object.entries(changes).forEach(([key, value]) => (value ? next.set(key, value) : next.delete(key)))
    if (!('page' in changes)) next.delete('page')
    setSearchParams(next)
  }
  const hasFilters = FILTER_KEYS.some((key) => key !== 'page' && filters[key])

  return (
    <>
      <PageHeader eyebrow="Decision support" title="Clinical alerts"
        actions={<Button variant="secondary" onClick={reload} loading={loading && Boolean(data)}>Refresh</Button>} />
      <Disclaimer />
      <Panel flush>
        <div className="filter-bar cdss-filters">
          <SelectField label="Status" placeholder="Needs attention" options={ALERT_STATUS_OPTIONS}
            value={filters.status} onChange={(event) => update({ status: event.target.value })} />
          <SelectField label="Severity" placeholder="Any" options={SEVERITY_OPTIONS} value={filters.severity}
            onChange={(event) => update({ severity: event.target.value })} />
          <SelectField label="Type" placeholder="Any" options={ALERT_TYPE_OPTIONS} value={filters.alert_type}
            onChange={(event) => update({ alert_type: event.target.value })} />
          {hasFilters && (
            <Button variant="link" className="filter-bar__clear" onClick={() => setSearchParams(new URLSearchParams())}>
              Clear filters
            </Button>
          )}
        </div>
        {!filters.status && (
          <p className="panel-inset muted-text">
            Showing open alerts, and critical alerts until someone acknowledges them. Acknowledging does not
            resolve an alert: it resolves when the data changes.
          </p>
        )}

        {error && (
          <div className="panel-inset">
            <Alert variant="error">{getErrorMessage(error, 'Could not load alerts.')}</Alert>
          </div>
        )}

        {loading && !data ? (
          <LoadingBlock label="Loading alerts" />
        ) : data?.results.length ? (
          <>
            <AlertTable alerts={data.results} onChanged={reload} showPatient />
            <Pagination page={page} pageSize={PAGE_SIZE} count={data.count}
              onPageChange={(next) => update({ page: String(next) })} />
          </>
        ) : (
          <EmptyState icon={CheckCircleIcon} title={hasFilters ? 'No alerts match' : 'No alerts need attention'}>
            {hasFilters ? 'Try other filters.' : 'New alerts appear here when lab results or case data change.'}
          </EmptyState>
        )}
      </Panel>
    </>
  )
}

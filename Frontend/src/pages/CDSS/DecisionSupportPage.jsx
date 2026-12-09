// Patient decision support (module 10): alerts, MELD / Milan / AFP / donor cards with explanations,
// lab trends, recommendations and the doctor's decision. Staff with cdss.view only.
import { useCallback, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { getErrorMessage } from '../../api/auth'
import { getCdssSummary, listAssessments, runAssessments } from '../../api/cdss'
import Alert from '../../components/ui/Alert'
import Button from '../../components/ui/Button'
import { ConfirmDialog, EmptyState, LoadingBlock } from '../../components/ui/Feedback'
import { CheckCircleIcon, ScanIcon, TargetIcon } from '../../components/ui/icons'
import PageHeader from '../../components/ui/PageHeader'
import Panel from '../../components/ui/Panel'
import SelectField from '../../components/ui/SelectField'
import { useApi } from '../../hooks/useApi'
import { formatDateTime } from '../../utils/format'
import LabTrendChart from '../Labs/LabTrendChart'
import '../Labs/Labs.css'
import { AlertTable, DecisionBar, Disclaimer, RuleCard, StatusBadge } from './cdssParts'
import { DONOR_LABEL, chartableTests, decisionText, formatNumber } from './cdssDisplay'
import './CDSS.css'

const LIVER_RULES = ['MELD', 'MILAN', 'AFP', 'ABNORMAL_LAB', 'MISSING_TEST']
const DIALYSIS_OPTIONS = [
  { value: '', label: 'Not recorded' },
  { value: 'yes', label: 'Yes: dialysis twice in the past 7 days' },
  { value: 'no', label: 'No' },
]

const FINDING = { absent: 'Absent', present: 'Present', indeterminate: 'Indeterminate' }

/** Confirmed imaging the Milan check used: the reviewed AI analysis and the study's report (from the snapshot). */
function ImagingSummary({ imaging, patientId }) {
  if (!imaging?.available) {
    return (
      <Panel title="Imaging">
        <EmptyState icon={ScanIcon} title="No confirmed imaging">
          {imaging?.awaiting_review?.length
            ? `AI analysis ${imaging.awaiting_review.map((i) => `#${i}`).join(', ')} is waiting for radiologist review.`
            : 'Milan needs an AI liver analysis reviewed by a radiologist and a signed report.'}
        </EmptyState>
      </Panel>
    )
  }
  const report = imaging.report
  return (
    <Panel title="Imaging" subtitle={`Reviewed AI analysis #${imaging.analysis_id} · scan ${imaging.scan_date} (${imaging.age_days} days ago)`}
      action={<Button as={Link} variant="secondary" size="sm" to={`/patients/${patientId}`}>Open imaging</Button>}>
      <dl className="detail-list">
        <div><dt>Review</dt><dd>{imaging.review_status} by {imaging.reviewed_by || '—'} · {formatDateTime(imaging.reviewed_at)}</dd></div>
        <div><dt>Liver volume</dt><dd>{imaging.confirmed_liver_volume_ml ? `${formatNumber(imaging.confirmed_liver_volume_ml)} mL` : '—'}</dd></div>
        <div><dt>Lesions used</dt><dd>{imaging.lesions.length
          ? imaging.lesions.map((l) => `#${l.number}: ${l.diameter_mm ?? '?'} mm${l.segment ? ` (seg. ${l.segment})` : ''}${
            l.counts_as_hcc === true ? ', HCC' : l.counts_as_hcc === false ? ', not HCC' : ', not classified'}`).join('; ')
          : 'None'}{imaging.rejected_lesions ? ` · ${imaging.rejected_lesions} rejected by the radiologist` : ''}</dd></div>
        <div><dt>Report</dt><dd>{report ? `${report.status}${report.signed_at ? ` ${formatDateTime(report.signed_at)}` : ''}` : 'Not written'}</dd></div>
        {report && (
          <>
            <div><dt>Impression</dt><dd>{report.impression || '—'}{report.lirads_category && ` (${report.lirads_category})`}</dd></div>
            <div><dt>Macrovascular invasion</dt><dd>{FINDING[report.vascular_invasion] || 'Not stated'}</dd></div>
            <div><dt>Extrahepatic spread</dt><dd>{FINDING[report.extrahepatic_spread] || 'Not stated'}</dd></div>
          </>
        )}
        <div><dt>Model</dt><dd>{imaging.model_version || '—'}</dd></div>
      </dl>
    </Panel>
  )
}

function PatientHeader({ patient }) {
  const items = [
    ['MRN', patient.mrn],
    ['Age', `${patient.age} · ${patient.sex}`],
    ['Blood group', patient.blood_group || 'Not recorded'],
    ['Weight', patient.weight_kg ? `${formatNumber(patient.weight_kg)} kg` : 'Not recorded'],
    ['BMI', patient.bmi ?? 'Not recorded'],
    ['Category', patient.category.replace('_', ' ')],
  ]
  return (
    <dl className="detail-list cdss-header">
      {items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
  )
}

function RecalculateButton({ patientId, onDone }) {
  const [open, setOpen] = useState(false)
  const [dialysis, setDialysis] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const run = async () => {
    setBusy(true); setError('')
    try {
      await runAssessments(patientId, dialysis === '' ? null : dialysis === 'yes')
      setOpen(false)
      onDone()
    } catch (err) {
      setError(getErrorMessage(err, 'Could not recalculate.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Button variant="secondary" onClick={() => { setOpen(true); setError('') }}>Recalculate</Button>
      <ConfirmDialog open={open} title="Recalculate decision support" confirmLabel="Recalculate" busy={busy}
        onConfirm={run} onCancel={() => setOpen(false)}>
        <p>Runs every rule again with the latest data. Earlier assessments and decisions are kept.</p>
        <SelectField label="Dialysis status" options={DIALYSIS_OPTIONS} value={dialysis}
          hint="Not stored elsewhere in LiverLink. Used for MELD for up to 7 days."
          onChange={(event) => setDialysis(event.target.value)} />
        {error && <Alert variant="error">{error}</Alert>}
      </ConfirmDialog>
    </>
  )
}

function LiverAssessment({ assessment, canDecide, onDecided }) {
  const { results } = assessment
  const recommendations = assessment.recommendation ? assessment.recommendation.split('\n') : []
  return (
    <Panel title="Liver assessment" subtitle={`Calculated ${formatDateTime(assessment.created_at)}`}>
      <DecisionBar assessment={assessment} canDecide={canDecide} onDecided={onDecided} />
      {recommendations.length > 0 && (
        <div className="cdss-recs">
          <span className="cdss-card__label">Recommendations</span>
          <ul className="cdss-list">{recommendations.map((text) => <li key={text}>{text}</li>)}</ul>
        </div>
      )}
      <div className="cdss-cards">
        <RuleCard rule="MELD" result={results.MELD} assessment={assessment}>
          {results.MELD.values?.meld != null && (
            <p className="cdss-card__sub">
              MELD {results.MELD.values.meld}
              {results.MELD.values.meld3 != null && ` · MELD 3.0 ${results.MELD.values.meld3} (for information)`}
            </p>
          )}
        </RuleCard>
        <RuleCard rule="MILAN" result={results.MILAN} assessment={assessment}>
          {/* AFP shown next to Milan; it never changes the Milan status. */}
          <p className="cdss-card__sub">AFP: <StatusBadge status={results.AFP.status} rule="AFP" /></p>
        </RuleCard>
        {LIVER_RULES.slice(2).map((rule) => (
          <RuleCard key={rule} rule={rule} result={results[rule]} assessment={assessment} />
        ))}
      </div>
    </Panel>
  )
}

function DonorAssessment({ assessment, canDecide, onDecided }) {
  const result = assessment.results.DONOR
  const recommendations = assessment.recommendation ? assessment.recommendation.split('\n') : []
  return (
    <Panel title={`Donor check: ${assessment.patient_name}`}
      subtitle={`${assessment.patient_mrn} · case #${assessment.case} · calculated ${formatDateTime(assessment.created_at)}`}>
      <DecisionBar assessment={assessment} canDecide={canDecide} onDecided={onDecided} />
      {recommendations.length > 0 && (
        <ul className="cdss-list cdss-recs">{recommendations.map((text) => <li key={text}>{text}</li>)}</ul>
      )}
      <RuleCard rule="DONOR" result={result} assessment={assessment}>
        <div className="table-wrap">
          <table className="data-table cdss-checks">
            <thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col">Detail</th></tr></thead>
            <tbody>
              {result.values.checks.map((check) => (
                <tr key={check.code}>
                  <td>{check.label}</td>
                  <td><StatusBadge status={check.status} /></td>
                  <td>{check.text}{check.missing && <div className="cell-secondary">Missing: {check.missing}</div>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </RuleCard>
      <p className="muted-text cdss-note">“{DONOR_LABEL}” does not cover anatomy, steatosis, psychosocial or full
        medical evaluation.</p>
    </Panel>
  )
}

function LabTrends({ labs }) {
  const tests = chartableTests(labs)
  const [code, setCode] = useState('')
  if (!tests.length) {
    return <Panel title="Key labs"><EmptyState icon={TargetIcon} title="No lab results yet" /></Panel>
  }
  const selected = tests.find((t) => t.code === code) || tests[0]
  const points = selected.points.map((p) => ({ date: p.time, value: p.value, flag: p.flag }))
  return (
    <Panel title="Key labs" subtitle="Latest results used by the rules (newest 12 per test).">
      <SelectField label="Test" value={selected.code} options={tests.map((t) => ({ value: t.code, label: t.name }))}
        onChange={(event) => setCode(event.target.value)} />
      <LabTrendChart points={points} testName={selected.name} unit={selected.unit} normalMin={null} normalMax={null} />
    </Panel>
  )
}

/** Remounted (new key) after a decision or recalculation, so it reloads. */
function History({ patientId }) {
  const loader = useCallback(() => listAssessments(patientId, { page_size: 20 }), [patientId])
  const { data, error } = useApi(loader)
  return (
    <Panel title="Assessment history" subtitle="Earlier results and decisions are kept unchanged." collapsible flush>
      {error && <div className="panel-inset"><Alert variant="error">{getErrorMessage(error)}</Alert></div>}
      {data?.results?.length ? (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr><th scope="col">When</th><th scope="col">Type</th><th scope="col">Result</th>
                <th scope="col">Decision</th><th scope="col">Trigger</th></tr>
            </thead>
            <tbody>
              {data.results.map((a) => (
                <tr key={a.id}>
                  <td>{formatDateTime(a.created_at)}{a.is_current && <div className="cell-secondary">Current</div>}</td>
                  <td>{a.assessment_type === 'liver_assessment' ? 'Liver' : `Donor (${a.patient_mrn})`}</td>
                  <td>
                    {a.assessment_type === 'liver_assessment'
                      ? `MELD-Na ${a.meld_na_score ?? '—'} · Milan ${a.milan_status || '—'}`
                      : <StatusBadge status={a.overall_status} rule="DONOR" />}
                  </td>
                  <td>
                    {decisionText(a)}
                    {a.decision_reason && <div className="cell-secondary">{a.decision_reason}</div>}
                  </td>
                  <td className="muted-text">{a.trigger.replace('_', ' ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : data && <p className="panel-inset muted-text">No assessments yet.</p>}
    </Panel>
  )
}

export default function DecisionSupportPage() {
  const { id } = useParams()
  const [historyKey, setHistoryKey] = useState(0)
  const loader = useCallback(() => getCdssSummary(id), [id])
  const { data, error, loading, reload } = useApi(loader)
  const refresh = () => {
    reload()
    setHistoryKey((k) => k + 1)
  }
  const back = { to: `/patients/${id}`, label: 'Patient profile' }

  if (loading && !data) return <LoadingBlock label="Loading decision support" />
  if (error && !data) {
    return (
      <>
        <PageHeader back={back} title="Decision support" />
        <Alert variant="error">{getErrorMessage(error, 'Could not load decision support for this patient.')}</Alert>
      </>
    )
  }

  const { patient } = data
  const liver = data.assessments.find((a) => a.assessment_type === 'liver_assessment')
  const donors = data.assessments.filter((a) => a.assessment_type === 'donor_suitability')
  const etiology = data.medical_history.filter((h) => h.history_type === 'liver_etiology')

  return (
    <>
      <PageHeader back={back} eyebrow="Decision support" title={patient.full_name}
        actions={(
          <>
            <Button variant="secondary" as={Link} to={`/patients/${id}/medical-record`}>Medical record</Button>
            {data.can_run && <RecalculateButton patientId={id} onDone={refresh} />}
          </>
        )} />
      <Disclaimer />
      <PatientHeader patient={patient} />

      <div className="content-stack">
        <Panel title="Active alerts" subtitle="Open alerts, and critical alerts until someone acknowledges them." flush>
          {data.alerts.length ? <AlertTable alerts={data.alerts} onChanged={refresh} /> : (
            <EmptyState icon={CheckCircleIcon} title="No alerts need attention" />
          )}
        </Panel>

        {liver ? (
          <LiverAssessment assessment={liver} canDecide={data.can_decide} onDecided={refresh} />
        ) : patient.category !== 'donor' && (
          <Panel title="Liver assessment">
            <EmptyState icon={TargetIcon} title="No assessment yet">
              It is created automatically when lab results arrive{data.can_run ? ', or use Recalculate' : ''}.
            </EmptyState>
          </Panel>
        )}

        {donors.map((assessment) => (
          <DonorAssessment key={assessment.id} assessment={assessment} canDecide={data.can_decide}
            onDecided={refresh} />
        ))}

        <div className="content-grid">
          <div className="content-stack">
            <LabTrends labs={data.labs} />
          </div>
          <div className="content-stack">
            <Panel title="Clinical context">
              <dl className="detail-list">
                <div><dt>Cause of liver disease</dt>
                  <dd>{etiology.length ? etiology.map((h) => h.description).join('; ') : 'Not recorded'}</dd></div>
                <div><dt>Active diagnoses</dt>
                  <dd>{data.diagnoses.length
                    ? data.diagnoses.map((d) => `${d.icd10_code} ${d.description}`).join('; ') : 'None recorded'}</dd></div>
              </dl>
            </Panel>
            <ImagingSummary imaging={liver?.input_snapshot?.imaging} patientId={id} />
            {data.missing.length > 0 && (
              <Panel title="Missing items" subtitle="Inputs that are absent or out of date.">
                <ul className="cdss-list">{data.missing.map((m) => <li key={m}>{m}</li>)}</ul>
              </Panel>
            )}
          </div>
        </div>

        <History key={historyKey} patientId={id} />
      </div>
    </>
  )
}

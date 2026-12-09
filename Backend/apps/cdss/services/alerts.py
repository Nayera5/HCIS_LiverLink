"""
Alert reconciliation: make the active alerts of one assessment scope match the flags of its newest run.
Same dedup_key = same alert. Acknowledging never resolves an alert; only changed data does.
"""
from apps.notifications import events

from ..models import ClinicalAlert
from . import collectors

A = ClinicalAlert
RANK = ClinicalAlert.SEVERITY_RANK
NOTIFY_SEVERITIES = ('warning', 'critical')


def scope_prefix(assessment_type, patient_id, case_donor_id=None):
    """Alerts of one liver assessment (per patient) or one donor check (per case donor)."""
    return f'{assessment_type}:{patient_id}:{case_donor_id or 0}:'


def reconcile(assessment, flags, now):
    """Create new alerts, update changed ones, resolve cleared ones. Returns alerts to notify about."""
    prefix = scope_prefix(assessment.assessment_type, assessment.patient_id, assessment.case_donor_id)
    active = {a.dedup_key: a for a in A.objects.select_for_update()
              .filter(dedup_key__startswith=prefix).exclude(status=A.Status.RESOLVED)}
    to_notify, seen = [], set()
    for flag in flags:
        key = prefix + flag.key
        seen.add(key)
        alert = active.get(key)
        if alert is None:
            alert = A.objects.create(
                patient_id=assessment.patient_id, assessment=assessment, alert_type=flag.alert_type,
                severity=flag.severity, message=flag.message, rule_code=flag.rule_code, dedup_key=key,
                details=flag.details, created_at=now)
            to_notify.append(alert)
            continue
        escalated = RANK[flag.severity] > RANK[alert.severity]
        alert.assessment = assessment
        alert.alert_type, alert.severity, alert.message = flag.alert_type, flag.severity, flag.message
        alert.rule_code, alert.details = flag.rule_code, flag.details
        if escalated:  # more serious than what was acknowledged: open it again
            alert.status, alert.acknowledged_by, alert.acknowledged_at = A.Status.OPEN, None, None
            to_notify.append(alert)
        alert.save()
    for key, alert in active.items():
        if key not in seen:
            resolve(alert, now)
    return [a for a in to_notify
            if a.severity in NOTIFY_SEVERITIES and a.alert_type != A.AlertType.MISSING_TEST]


def resolve(alert, now):
    alert.status, alert.resolved_at = A.Status.RESOLVED, now
    alert.save(update_fields=['status', 'resolved_at', 'updated_at'])


def resolve_scope(assessment_type, patient_id, case_donor_id, now):
    """Resolve every active alert of a scope (e.g. a donor withdrawn from the case)."""
    for alert in A.objects.filter(dedup_key__startswith=scope_prefix(assessment_type, patient_id, case_donor_id)) \
            .exclude(status=A.Status.RESOLVED):
        resolve(alert, now)


def notify_new(patient, alerts):
    """Tell the care team about new warning/critical alerts (in-app only)."""
    if not alerts:
        return 0
    cases = collectors.open_cases_for(patient)
    fallback = None
    if not cases:
        latest = patient.encounters.select_related('staff__user').order_by('-encounter_date').first()
        fallback = latest.staff if latest else None
    return events.clinical_alerts_raised(patient, alerts, cases=cases, fallback_staff=fallback)

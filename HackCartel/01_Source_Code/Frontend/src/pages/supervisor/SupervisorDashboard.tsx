import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Building2, CheckCircle2, Clock3, RefreshCw, Users } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type DepartmentWorkloadSummary, type StaffGrievanceQueueItem } from "../../api/staff";
import { useLanguage } from "../../i18n/LanguageContext";
import type { TranslationKey } from "../../i18n/translations";
import { supervisorApiErrorMessage, supervisorCaseLabel } from "./supervisor-api-error";
import "./supervisor-pages.css";

const statusKeys: Record<StaffGrievanceQueueItem["status"], TranslationKey> = {
  SUBMITTED: "statusSubmitted",
  ASSIGNED: "statusAssigned",
  IN_PROGRESS: "statusInProgress",
  RESOLVED: "statusResolved",
  CLOSED: "statusClosed",
  REOPENED: "statusReopened",
};

const priorityKeys: Record<StaffGrievanceQueueItem["priority"], TranslationKey> = {
  LOW: "priorityLow",
  MEDIUM: "priorityMedium",
  HIGH: "priorityHigh",
  CRITICAL: "priorityCritical",
};

export default function SupervisorDashboard() {
  const { departmentId } = useSupervisorDepartment();
  const { t } = useLanguage();
  const [workload, setWorkload] = useState<DepartmentWorkloadSummary | null>(null);
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) {
      setLoading(false);
      setWorkload(null);
      setItems([]);
      setError(t("noAuthorizedSupervisorDepartment"));
      return;
    }
    setLoading(true); setError("");
    try {
      const [workloadResponse, queueResponse] = await Promise.all([
        staffApi.getDepartmentWorkload(departmentId),
        staffApi.getAllStaffQueue({ department_id: departmentId }),
      ]);
      setWorkload(workloadResponse.data);
      setItems(queueResponse.items);
    } catch (caught) {
      setWorkload(null);
      setItems([]);
      setError(supervisorApiErrorMessage(caught, t("supervisorDashboardLoadError")));
    } finally { setLoading(false); }
  }, [departmentId, t]);

  useEffect(() => { void Promise.resolve().then(load); }, [load]);
  const urgent = useMemo(() => items.filter((item) => item.is_overdue || item.remaining_seconds <= 86400).sort((a, b) => a.remaining_seconds - b.remaining_seconds).slice(0, 6), [items]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header">
        <div><div className="supervisor-eyebrow">{t("workspaceLabel")}</div><h1>{t("departmentDashboardTitle")}</h1><p>{t("liveDepartmentOverview")}</p></div>
        <div className="supervisor-header-actions"><button className="supervisor-button" type="button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />{t("refresh")}</button></div>
      </header>
      {error && <div className="supervisor-alert" role="alert"><AlertTriangle size={18} /><span>{error}</span><button type="button" onClick={() => void load()}>{t("retry")}</button></div>}
      <section className="supervisor-metric-grid">
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>{t("openGrievances")}</span><div className="supervisor-metric-icon"><Building2 size={18} /></div></div><strong>{workload?.open_total ?? "—"}</strong><small>{t("activeDepartmentQueue")}</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>{t("submittedReopened")}</span><div className="supervisor-metric-icon"><Clock3 size={18} /></div></div><strong>{workload ? workload.submitted_count + workload.reopened_count : "—"}</strong><small>{t("awaitingAssignmentAction")}</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>{t("overdueOpenCases")}</span><div className="supervisor-metric-icon"><AlertTriangle size={18} /></div></div><strong>{workload?.overdue_open_count ?? "—"}</strong><small>{t("openCasesPastSla")}</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>{t("activeOfficers")}</span><div className="supervisor-metric-icon"><Users size={18} /></div></div><strong>{workload?.active_officer_count ?? "—"}</strong><small>{t("eligibleOfficerMemberships")}</small></article>
      </section>
      <div className="supervisor-columns">
        <section className="supervisor-panel">
          <div className="supervisor-panel-heading"><div><h2>{t("priorityMonitor")}</h2><p>{t("dueWithin24hCases")}</p></div><CheckCircle2 size={19} /></div>
          {loading ? <div className="supervisor-loading-state">{t("loadingCases")}</div> : error ? <div className="supervisor-empty"><AlertTriangle size={24} /><h3>{t("priorityMonitorUnavailable")}</h3><p>{t("retryLoadSlaAlerts")}</p></div> : urgent.length === 0 ? <div className="supervisor-empty"><CheckCircle2 size={24} /><h3>{t("noImmediateSlaAlerts")}</h3><p>{t("noCasesNeedImmediateAttention")}</p></div> : <div className="supervisor-table-wrap"><table className="supervisor-table"><thead><tr><th>{t("reference")}</th><th>{t("category")}</th><th>{t("priority")}</th><th>{t("status")}</th><th>{t("sla")}</th></tr></thead><tbody>{urgent.map((item) => <tr key={item.grievance_id}><td><span className="supervisor-reference">{item.tracking_number}</span></td><td><div className="supervisor-table-title">{supervisorCaseLabel(item)}</div><div className="supervisor-table-sub">{item.taluka_name}</div></td><td><span className={`supervisor-status priority-${item.priority.toLowerCase()}`}>{t(priorityKeys[item.priority])}</span></td><td><span className={`supervisor-status status-${item.status.toLowerCase()}`}>{t(statusKeys[item.status])}</span></td><td>{item.is_overdue ? t("overdue") : t("hoursRemaining").replace("{hours}", String(Math.ceil(item.remaining_seconds / 3600)))}</td></tr>)}</tbody></table></div>}
        </section>
        <aside className="supervisor-aside">
          <section className="supervisor-panel supervisor-aside-card"><h3>{t("departmentWorkload")}</h3><div className="supervisor-key-value"><span>{t("statusSubmitted")}</span><strong>{workload?.submitted_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("statusAssigned")}</span><strong>{workload?.assigned_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("statusInProgress")}</span><strong>{workload?.in_progress_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("statusResolved")}</span><strong>{workload?.resolved_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("statusClosed")}</span><strong>{workload?.closed_count ?? "—"}</strong></div></section>
          <section className="supervisor-panel supervisor-aside-card"><h3>{t("slaRisk")}</h3><div className="supervisor-key-value"><span>{t("overdueOpen")}</span><strong>{workload?.overdue_open_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("dueWithin24Hours")}</span><strong>{workload?.due_within_24_hours_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>{t("sensitiveOpen")}</span><strong>{workload?.sensitive_open_count ?? "—"}</strong></div></section>
        </aside>
      </div>
    </main>
  );
}

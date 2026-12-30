import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Building2, CheckCircle2, Clock3, RefreshCw, Users } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type DepartmentWorkloadSummary, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage, supervisorCaseLabel } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function SupervisorDashboard() {
  const { departmentId } = useSupervisorDepartment();
  const [workload, setWorkload] = useState<DepartmentWorkloadSummary | null>(null);
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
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
      setError(supervisorApiErrorMessage(caught, "Unable to load supervisor dashboard data."));
    } finally { setLoading(false); }
  }, [departmentId]);

  useEffect(() => { void Promise.resolve().then(load); }, [load]);
  const urgent = useMemo(() => items.filter((item) => item.is_overdue || item.remaining_seconds <= 86400).sort((a, b) => a.remaining_seconds - b.remaining_seconds).slice(0, 6), [items]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header">
        <div><div className="supervisor-eyebrow">SUPERVISOR WORKSPACE</div><h1>Department <span>Dashboard</span></h1><p>Live operational overview for your authorised department.</p></div>
        <div className="supervisor-header-actions"><button className="supervisor-button" type="button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />Refresh</button></div>
      </header>
      {error && <div className="supervisor-alert" role="alert"><AlertTriangle size={18} /><span>{error}</span><button type="button" onClick={() => void load()}>Retry</button></div>}
      <section className="supervisor-metric-grid">
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Open grievances</span><div className="supervisor-metric-icon"><Building2 size={18} /></div></div><strong>{workload?.open_total ?? "—"}</strong><small>Active departmental queue</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Submitted / Reopened</span><div className="supervisor-metric-icon"><Clock3 size={18} /></div></div><strong>{workload ? workload.submitted_count + workload.reopened_count : "—"}</strong><small>Awaiting assignment action</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Overdue</span><div className="supervisor-metric-icon"><AlertTriangle size={18} /></div></div><strong>{workload?.overdue_open_count ?? "—"}</strong><small>Open cases past SLA</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Active officers</span><div className="supervisor-metric-icon"><Users size={18} /></div></div><strong>{workload?.active_officer_count ?? "—"}</strong><small>Eligible officer memberships</small></article>
      </section>
      <div className="supervisor-columns">
        <section className="supervisor-panel">
          <div className="supervisor-panel-heading"><div><h2>Priority monitor</h2><p>Overdue and due-within-24-hours cases</p></div><CheckCircle2 size={19} /></div>
          {loading ? <div className="supervisor-loading-state">Loading live cases...</div> : error ? <div className="supervisor-empty"><AlertTriangle size={24} /><h3>Priority monitor unavailable</h3><p>Retry to load current SLA alerts.</p></div> : urgent.length === 0 ? <div className="supervisor-empty"><CheckCircle2 size={24} /><h3>No immediate SLA alerts</h3><p>No loaded department cases require immediate attention.</p></div> : <div className="supervisor-table-wrap"><table className="supervisor-table"><thead><tr><th>Reference</th><th>Category</th><th>Priority</th><th>Status</th><th>SLA</th></tr></thead><tbody>{urgent.map((item) => <tr key={item.grievance_id}><td><span className="supervisor-reference">{item.tracking_number}</span></td><td><div className="supervisor-table-title">{supervisorCaseLabel(item)}</div><div className="supervisor-table-sub">{item.taluka_name}</div></td><td><span className={`supervisor-status priority-${item.priority.toLowerCase()}`}>{item.priority}</span></td><td><span className={`supervisor-status status-${item.status.toLowerCase()}`}>{item.status.replace("_", " ")}</span></td><td>{item.is_overdue ? "Overdue" : `${Math.ceil(item.remaining_seconds / 3600)}h remaining`}</td></tr>)}</tbody></table></div>}
        </section>
        <aside className="supervisor-aside">
          <section className="supervisor-panel supervisor-aside-card"><h3>Department workload</h3><div className="supervisor-key-value"><span>Submitted</span><strong>{workload?.submitted_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>Assigned</span><strong>{workload?.assigned_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>In progress</span><strong>{workload?.in_progress_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>Resolved</span><strong>{workload?.resolved_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>Closed</span><strong>{workload?.closed_count ?? "—"}</strong></div></section>
          <section className="supervisor-panel supervisor-aside-card"><h3>SLA risk</h3><div className="supervisor-key-value"><span>Overdue open</span><strong>{workload?.overdue_open_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>Due within 24h</span><strong>{workload?.due_within_24_hours_count ?? "—"}</strong></div><div className="supervisor-key-value"><span>Sensitive open</span><strong>{workload?.sensitive_open_count ?? "—"}</strong></div></section>
        </aside>
      </div>
    </main>
  );
}

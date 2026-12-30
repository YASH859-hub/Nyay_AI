import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Building2, RefreshCw } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type DepartmentWorkloadSummary, type EligibleOfficerListResponse } from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function DepartmentOverview() {
  const { departmentId } = useSupervisorDepartment();
  const [workload, setWorkload] = useState<DepartmentWorkloadSummary | null>(null);
  const [officers, setOfficers] = useState<EligibleOfficerListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
    setLoading(true); setError("");
    try {
      const [workloadResponse, officerResponse] = await Promise.all([staffApi.getDepartmentWorkload(departmentId), staffApi.listDepartmentOfficers(departmentId)]);
      setWorkload(workloadResponse.data); setOfficers(officerResponse.data);
    } catch (caught) { setWorkload(null); setOfficers(null); setError(supervisorApiErrorMessage(caught, "Unable to load department overview.")); } finally { setLoading(false); }
  }, [departmentId]);
  useEffect(() => { void Promise.resolve().then(load); }, [load]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">DEPARTMENT OPERATIONS</div><h1>Department <span>Overview</span></h1><p>Authorised department capacity and SLA position.</p></div><button className="supervisor-button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />Refresh</button></header>
      {error && <div className="supervisor-alert"><AlertTriangle size={18} /><span>{error}</span><button onClick={() => void load()}>Retry</button></div>}
      <section className="supervisor-metric-grid">
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Department</span><div className="supervisor-metric-icon"><Building2 size={18} /></div></div><strong>{loading ? "—" : workload?.department_name || workload?.department_id || "Unavailable"}</strong><small>Exact authorised department</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Open total</span><div className="supervisor-metric-icon"><Building2 size={18} /></div></div><strong>{workload?.open_total ?? "—"}</strong><small>Non-terminal grievances</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Sensitive open</span><div className="supervisor-metric-icon"><AlertTriangle size={18} /></div></div><strong>{workload?.sensitive_open_count ?? "—"}</strong><small>Restricted workflow cases</small></article>
        <article className="supervisor-metric"><div className="supervisor-metric-top"><span>Active officers</span><div className="supervisor-metric-icon"><Building2 size={18} /></div></div><strong>{officers?.total ?? workload?.active_officer_count ?? "—"}</strong><small>Live active membership roster</small></article>
      </section>
      <section className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Department Status Summary</h2><p>Counts provided by the live workload API</p></div></div>
        {loading ? <div className="supervisor-loading-state">Loading department data...</div> : !workload ? <div className="supervisor-empty"><Building2 size={24}/><h3>Department data unavailable</h3><p>Retry to load current department workload.</p></div> : <div className="supervisor-officer-grid">
          {[["Submitted", workload.submitted_count], ["Assigned", workload.assigned_count], ["In progress", workload.in_progress_count], ["Resolved", workload.resolved_count], ["Reopened", workload.reopened_count], ["Closed", workload.closed_count], ["Overdue open", workload.overdue_open_count], ["Due in 24 hours", workload.due_within_24_hours_count], ["Sensitive open", workload.sensitive_open_count]].map(([label, value]) => <div className="supervisor-officer-card" key={String(label)}><div className="supervisor-officer-name"><strong>{String(label)}</strong></div><div className="supervisor-officer-counts"><div><strong>{Number(value)}</strong><span>records</span></div></div></div>)}
        </div>}
      </section>
    </main>
  );
}

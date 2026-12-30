import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, RefreshCw, Search } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type GrievanceStatus, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage, supervisorCaseLabel } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function GrievanceMonitoring() {
  const navigate = useNavigate();
  const { departmentId } = useSupervisorDepartment();
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<GrievanceStatus | "ALL">("ALL");
  const [overdue, setOverdue] = useState<"ALL" | "YES" | "NO">("ALL");
  const [query, setQuery] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
    setLoading(true); setError("");
    try {
      const response = await staffApi.getAllStaffQueue({
        department_id: departmentId,
        status: status === "ALL" ? undefined : status,
        overdue: overdue === "ALL" ? undefined : overdue === "YES",
      });
      setItems(response.items);
    } catch (caught) { setItems([]); setError(supervisorApiErrorMessage(caught, "Unable to load grievance monitoring records.")); } finally { setLoading(false); }
  }, [departmentId, status, overdue]);
  useEffect(() => { void Promise.resolve().then(load); }, [load]);

  const filtered = useMemo(() => items.filter((item) => {
    const needle = query.trim().toLowerCase();
    return !needle || item.tracking_number.toLowerCase().includes(needle) || item.category.toLowerCase().includes(needle);
  }), [items, query]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">DEPARTMENT OVERSIGHT</div><h1>Grievance <span>Monitoring</span></h1><p>Department-scoped workflow and SLA monitoring.</p></div><button className="supervisor-button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />Refresh</button></header>
      {error && <div className="supervisor-alert"><AlertTriangle size={18} /><span>{error}</span><button onClick={() => void load()}>Retry</button></div>}
      <section className="supervisor-panel">
        <div className="supervisor-panel-heading"><div><h2>Department grievances</h2><p>{loading ? "Loading live records..." : error ? "Records unavailable" : `${filtered.length} matching records`}</p></div></div>
        <div className="supervisor-toolbar">
          <Search size={16} /><input aria-label="Search grievances" placeholder="Search reference or category" value={query} onChange={(event) => setQuery(event.target.value)} />
          <select value={status} onChange={(event) => setStatus(event.target.value as GrievanceStatus | "ALL")}><option value="ALL">All statuses</option>{["SUBMITTED","ASSIGNED","IN_PROGRESS","RESOLVED","CLOSED","REOPENED"].map((value) => <option key={value} value={value}>{value.replace("_"," ")}</option>)}</select>
          <select value={overdue} onChange={(event) => setOverdue(event.target.value as "ALL" | "YES" | "NO")}><option value="ALL">All SLA states</option><option value="YES">Overdue</option><option value="NO">Not overdue</option></select>
        </div>
        {loading ? <div className="supervisor-loading-state">Loading grievance records...</div> : error ? <div className="supervisor-empty"><AlertTriangle size={24}/><h3>Records unavailable</h3><p>Retry to load the authorised department queue.</p></div> : filtered.length === 0 ? <div className="supervisor-empty"><Search size={24} /><h3>No matching grievances</h3><p>Change the filters or refresh to load current department records.</p></div> : <div className="supervisor-table-wrap"><table className="supervisor-table"><thead><tr><th>Reference</th><th>Category</th><th>Officer</th><th>Priority</th><th>Status</th><th>SLA</th><th>Action</th></tr></thead><tbody>{filtered.map((item) => <tr key={item.grievance_id}><td><span className="supervisor-reference">{item.tracking_number}</span></td><td><div className="supervisor-table-title">{supervisorCaseLabel(item)}</div><div className="supervisor-table-sub">{item.taluka_name}</div></td><td>{item.active_assignment?.officer_display_name || "Unassigned"}</td><td><span className={`supervisor-status priority-${item.priority.toLowerCase()}`}>{item.priority}</span></td><td><span className={`supervisor-status status-${item.status.toLowerCase()}`}>{item.status.replace("_"," ")}</span></td><td>{item.is_overdue ? "Overdue" : `${Math.ceil(item.remaining_seconds / 3600)}h remaining`}</td><td><button className="supervisor-button" onClick={() => navigate("/supervisor/assignments")}>Manage</button></td></tr>)}</tbody></table></div>}
      </section>
    </main>
  );
}

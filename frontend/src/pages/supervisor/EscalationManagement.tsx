import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage, supervisorCaseLabel } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function EscalationManagement() {
  const { departmentId } = useSupervisorDepartment();
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
    setLoading(true); setError("");
    try {
      const response = await staffApi.getAllStaffQueue({ department_id: departmentId });
      setItems(response.items);
    } catch (caught) { setItems([]); setError(supervisorApiErrorMessage(caught, "Unable to load escalation candidates.")); } finally { setLoading(false); }
  }, [departmentId]);
  useEffect(()=>{void Promise.resolve().then(load);},[load]);
  const escalations=useMemo(()=>items.filter((item)=>item.is_overdue||item.priority==="CRITICAL"||item.status==="REOPENED").sort((a,b)=>a.remaining_seconds-b.remaining_seconds),[items]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">RISK &amp; INTERVENTION</div><h1>Escalation <span>Management</span></h1><p>Review candidates filtered from live records by overdue SLA, critical priority or reopened status; this is not a backend escalation register.</p></div><button className="supervisor-button" onClick={()=>void load()} disabled={loading}><RefreshCw size={15}/>Refresh</button></header>
      {error&&<div className="supervisor-alert"><AlertTriangle size={18}/><span>{error}</span><button onClick={()=>void load()}>Retry</button></div>}
      <section className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Escalation candidates</h2><p>{loading?"Loading live records":error?"Data unavailable":`${escalations.length} cases meet review criteria`}</p></div><AlertTriangle size={19}/></div>
        {loading?<div className="supervisor-loading-state">Loading escalation records...</div>:error?<div className="supervisor-empty"><AlertTriangle size={24}/><h3>Escalation candidates unavailable</h3><p>Retry to load live SLA and grievance status signals.</p></div>:escalations.length===0?<div className="supervisor-empty"><AlertTriangle size={24}/><h3>No escalation candidates</h3><p>No overdue, critical or reopened records are currently loaded for this department.</p></div>:<div className="supervisor-table-wrap"><table className="supervisor-table"><thead><tr><th>Reference</th><th>Category</th><th>Review signal</th><th>Priority</th><th>Status</th><th>Officer</th></tr></thead><tbody>{escalations.map((item)=><tr key={item.grievance_id}><td><span className="supervisor-reference">{item.tracking_number}</span></td><td><div className="supervisor-table-title">{supervisorCaseLabel(item)}</div><div className="supervisor-table-sub">{item.taluka_name}</div></td><td>{item.is_overdue?"SLA overdue":item.priority==="CRITICAL"?"Critical priority":"Reopened grievance"}</td><td><span className={`supervisor-status priority-${item.priority.toLowerCase()}`}>{item.priority}</span></td><td><span className={`supervisor-status status-${item.status.toLowerCase()}`}>{item.status.replace("_"," ")}</span></td><td>{item.active_assignment?.officer_display_name||"Unassigned"}</td></tr>)}</tbody></table></div>}
      </section>
    </main>
  );
}

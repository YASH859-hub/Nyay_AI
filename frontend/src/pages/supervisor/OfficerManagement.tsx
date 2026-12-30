import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, RefreshCw, Users } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type EligibleOfficerListResponse } from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function OfficerManagement() {
  const { departmentId } = useSupervisorDepartment();
  const [officers, setOfficers] = useState<EligibleOfficerListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
    setLoading(true); setError("");
    try { setOfficers((await staffApi.listDepartmentOfficers(departmentId)).data); } catch (caught) { setOfficers(null); setError(supervisorApiErrorMessage(caught, "Unable to load active officer roster.")); } finally { setLoading(false); }
  }, [departmentId]);
  useEffect(() => { void Promise.resolve().then(load); }, [load]);

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">DEPARTMENT STAFF</div><h1>Officer <span>Management</span></h1><p>Active officer capacity and live workload in your department.</p></div><button className="supervisor-button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />Refresh</button></header>
      {error && <div className="supervisor-alert"><AlertTriangle size={18} /><span>{error}</span><button onClick={() => void load()}>Retry</button></div>}
      <section className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Officer roster</h2><p>{loading ? "Loading..." : error ? "Roster unavailable" : `${officers?.total ?? 0} active officer memberships`}</p></div><Users size={19} /></div>
        {loading ? <div className="supervisor-loading-state">Loading officer workload...</div> : error ? <div className="supervisor-empty"><AlertTriangle size={24}/><h3>Officer roster unavailable</h3><p>Retry to load current eligible officer memberships.</p></div> : !officers?.items.length ? <div className="supervisor-empty"><Users size={24} /><h3>No active officers</h3><p>The backend returned no eligible active officer memberships for this department.</p></div> : <div className="supervisor-officer-grid">{officers.items.map((officer) => {
          const name = officer.display_name?.trim() || "Unnamed officer";
          const initials = name.split(/\s+/).slice(0,2).map((part) => part[0]?.toUpperCase()).join("");
          return <article className="supervisor-officer-card" key={officer.membership_id}><div className="supervisor-officer-name"><div className="supervisor-officer-avatar">{initials}</div><div><strong>{name}</strong><span>Active department officer</span></div></div><div className="supervisor-officer-counts"><div><strong>{officer.active_assigned_count}</strong><span>Assigned</span></div><div><strong>{officer.active_in_progress_count}</strong><span>In progress</span></div><div><strong>{officer.active_overdue_count}</strong><span>Overdue</span></div></div></article>;
        })}</div>}
      </section>
    </main>
  );
}

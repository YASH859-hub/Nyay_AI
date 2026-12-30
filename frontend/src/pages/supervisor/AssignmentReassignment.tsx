import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, RefreshCw, UserRound } from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type EligibleOfficerSummary, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage, supervisorCaseLabel } from "./supervisor-api-error";
import "./supervisor-pages.css";

type AssignmentAction = "ASSIGN" | "REASSIGN";

export default function AssignmentReassignment() {
  const { departmentId } = useSupervisorDepartment();
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [officers, setOfficers] = useState<EligibleOfficerSummary[]>([]);
  const [selected, setSelected] = useState<StaffGrievanceQueueItem | null>(null);
  const [selectedAction, setSelectedAction] = useState<AssignmentAction | null>(null);
  const [selectedOfficer, setSelectedOfficer] = useState("");
  const [reason, setReason] = useState("");
  const [openingId, setOpeningId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) { setLoading(false); setError("No authorised supervisor department is available."); return; }
    setLoading(true); setError("");
    try {
      const [queue, roster] = await Promise.all([
        staffApi.getAllStaffQueue({ department_id: departmentId }),
        staffApi.listDepartmentOfficers(departmentId),
      ]);
      setItems(queue.items);
      setOfficers(roster.data.items);
    } catch (caught) { setItems([]); setOfficers([]); setError(supervisorApiErrorMessage(caught, "Unable to load assignments and officer roster.")); } finally { setLoading(false); }
  }, [departmentId]);
  useEffect(() => { void Promise.resolve().then(load); }, [load]);

  async function openAssignment(item: StaffGrievanceQueueItem) {
    setOpeningId(item.grievance_id);
    setError("");
    setSuccess("");
    try {
      const detail = await staffApi.getStaffGrievance(item.grievance_id);
      const action = detail.data.allowed_actions.includes("ASSIGN")
        ? "ASSIGN"
        : detail.data.allowed_actions.includes("REASSIGN")
          ? "REASSIGN"
          : null;
      if (!action) {
        setError("No assignment action is currently permitted for this grievance.");
        return;
      }
      setSelected(item);
      setSelectedAction(action);
      setSelectedOfficer("");
      setReason("");
    } catch (caught) {
      setError(supervisorApiErrorMessage(caught, "Unable to verify allowed assignment actions."));
    } finally {
      setOpeningId(null);
    }
  }

  async function submit() {
    if (!selected || !selectedAction || !selectedOfficer) { setError("Select an eligible officer before continuing."); return; }
    setSubmitting(true); setError(""); setSuccess("");
    try {
      const detail = await staffApi.getStaffGrievance(selected.grievance_id);
      const currentAction = detail.data.allowed_actions.includes("ASSIGN")
        ? "ASSIGN"
        : detail.data.allowed_actions.includes("REASSIGN")
          ? "REASSIGN"
          : null;
      if (currentAction !== selectedAction) {
        setSelected(null);
        setSelectedAction(null);
        await load();
        setError("The grievance state or permitted actions changed. Refresh the queue and review the action again.");
        return;
      }
      if (currentAction === "REASSIGN" && reason.trim().length < 10) {
        setError("Reassignment reason must contain at least 10 characters.");
        return;
      }
      if (
        currentAction === "REASSIGN" &&
        detail.data.active_assignment?.officer_membership_id === selectedOfficer
      ) {
        setError("Choose a different officer for reassignment.");
        return;
      }
      const idempotencyKey = crypto.randomUUID();
      if (currentAction === "REASSIGN") {
        await staffApi.reassign(selected.grievance_id, { officer_membership_id: selectedOfficer, expected_version: detail.data.version, reason: reason.trim() }, idempotencyKey);
      } else {
        await staffApi.assign(selected.grievance_id, { officer_membership_id: selectedOfficer, expected_version: detail.data.version, assignment_reason: reason.trim() || null }, idempotencyKey);
      }
      setSuccess("Assignment action completed.");
      setSelected(null);
      setSelectedAction(null);
      await load();
    } catch (caught) {
      setError(supervisorApiErrorMessage(caught, "The assignment action could not be completed."));
    } finally { setSubmitting(false); }
  }

  return (
    <main className="supervisor-page">
      <header className="supervisor-page-header"><div><div className="supervisor-eyebrow">WORKLOAD CONTROL</div><h1>Assignment &amp; <span>Reassignment</span></h1><p>Human-authorised assignment actions for department grievances.</p></div><button className="supervisor-button" onClick={() => void load()} disabled={loading}><RefreshCw size={15} />Refresh</button></header>
      {error && <div className="supervisor-alert"><AlertTriangle size={18} /><span>{error}</span><button onClick={() => setError("")}>Dismiss</button></div>}
      {success && <div className="supervisor-alert" style={{ background:"#ecfdf5",borderColor:"#a7f3d0",color:"#115e59" }}><UserRound size={18} /><span>{success}</span><button onClick={() => setSuccess("")}>Dismiss</button></div>}
      <section className="supervisor-panel"><div className="supervisor-panel-heading"><div><h2>Grievance assignments</h2><p>{loading ? "Loading..." : error && items.length === 0 ? "Records unavailable" : `${items.length} department records`}</p></div></div>
        {loading ? <div className="supervisor-loading-state">Loading assignment records...</div> : error && items.length === 0 ? <div className="supervisor-empty"><AlertTriangle size={24}/><h3>Assignment records unavailable</h3><p>Retry to load the authorised queue and officer roster.</p></div> : items.length === 0 ? <div className="supervisor-empty"><UserRound size={24} /><h3>No department grievances</h3><p>No authorised queue records are available for assignment.</p></div> : <div className="supervisor-table-wrap"><table className="supervisor-table"><thead><tr><th>Reference</th><th>Category</th><th>Current officer</th><th>Status</th><th>Action</th></tr></thead><tbody>{items.map((item) => <tr key={item.grievance_id}><td><span className="supervisor-reference">{item.tracking_number}</span></td><td><div className="supervisor-table-title">{supervisorCaseLabel(item)}</div><div className="supervisor-table-sub">{item.taluka_name}</div></td><td>{item.active_assignment?.officer_display_name || "Unassigned"}</td><td><span className={`supervisor-status status-${item.status.toLowerCase()}`}>{item.status.replace("_"," ")}</span></td><td><button className="supervisor-button" disabled={openingId !== null || officers.length === 0} onClick={() => void openAssignment(item)}>{openingId === item.grievance_id ? "Checking..." : "Review action"}</button></td></tr>)}</tbody></table></div>}
      </section>
      {selected && selectedAction && <div className="supervisor-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="supervisor-assignment-title"><div className="supervisor-modal"><div className="supervisor-modal-header"><h2 id="supervisor-assignment-title">{selectedAction === "REASSIGN" ? "Reassign grievance" : "Assign grievance"}</h2><button className="supervisor-modal-close" aria-label="Close" onClick={() => { setSelected(null); setSelectedAction(null); }}>×</button></div><div className="supervisor-modal-body"><label>Reference<input value={selected.tracking_number} readOnly /></label><label>Officer<select value={selectedOfficer} onChange={(event) => setSelectedOfficer(event.target.value)}><option value="">Select an eligible officer</option>{officers.filter((officer) => selectedAction !== "REASSIGN" || officer.membership_id !== selected.active_assignment?.officer_membership_id).map((officer) => <option key={officer.membership_id} value={officer.membership_id}>{officer.display_name || "Unnamed officer"} — {officer.total_active_count} active</option>)}</select></label><label>{selectedAction === "REASSIGN" ? "Mandatory reassignment reason" : "Assignment reason (optional)"}<textarea value={reason} onChange={(event) => setReason(event.target.value)} maxLength={500} /></label></div><div className="supervisor-modal-footer"><button className="supervisor-button" onClick={() => { setSelected(null); setSelectedAction(null); }}>Cancel</button><button className="supervisor-button primary" onClick={() => void submit()} disabled={submitting}>{submitting ? "Submitting..." : `Confirm ${selectedAction === "REASSIGN" ? "reassignment" : "assignment"}`}</button></div></div></div>}
    </main>
  );
}

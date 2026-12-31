import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, RefreshCw, Search, ClipboardList,
  Clock3, UserCheck, ArrowRightLeft,
  ShieldCheck, X, CheckCircle2
} from "lucide-react";

import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import {
  staffApi,
  type EligibleOfficerSummary,
  type StaffGrievanceQueueItem
} from "../../api/staff";

import {
  supervisorApiErrorMessage,
  supervisorCaseLabel
} from "./supervisor-api-error";

import "./supervisor-pages.css";

type AssignmentAction = "ASSIGN" | "REASSIGN";
type StatusFilter = "ALL" | "SUBMITTED" | "ASSIGNED" | "IN_PROGRESS" | "REOPENED";

export default function AssignmentReassignment() {
  const { departmentId } = useSupervisorDepartment();

  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [officers, setOfficers] = useState<EligibleOfficerSummary[]>([]);

  const [selected, setSelected] = useState<StaffGrievanceQueueItem | null>(null);
  const [selectedAction, setSelectedAction] = useState<AssignmentAction | null>(null);
  const [selectedOfficer, setSelectedOfficer] = useState("");
  const [reason, setReason] = useState("");

  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");

  const [initialLoading, setInitialLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [openingId, setOpeningId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  const loadedDepartment = useRef<string | null>(null);
  const loadRequest = useRef(0);
  const submittingRef = useRef(false);

  const load = useCallback(async () => {
    if (!departmentId) {
      loadRequest.current += 1;
      loadedDepartment.current = null;
      setInitialLoading(false);
      setRefreshing(false);
      setItems([]);
      setOfficers([]);
      setSelected(null);
      setSelectedAction(null);
      setSelectedOfficer("");
      setReason("");
      setError("No authorised supervisor department is available.");
      return;
    }

    const firstLoad = loadedDepartment.current !== departmentId;

    if (firstLoad) {
      setInitialLoading(true);
      setItems([]);
      setOfficers([]);
      setSelected(null);
      setSelectedAction(null);
      setSelectedOfficer("");
      setReason("");
    }

    setRefreshing(true);
    setError("");
    const requestId = ++loadRequest.current;

    try {
      const [queue, roster] = await Promise.allSettled([
        staffApi.getAllStaffQueue({ department_id: departmentId }),
        staffApi.listDepartmentOfficers(departmentId)
      ]);

      if (requestId !== loadRequest.current) return;

      const loadErrors: string[] = [];

      if (queue.status === "fulfilled") {
        setItems(queue.value.items);
      } else {
        setItems([]);
        loadErrors.push(
          supervisorApiErrorMessage(
            queue.reason,
            "Unable to load the department grievance queue."
          )
        );
      }

      if (roster.status === "fulfilled") {
        const response = roster.value.data;
        if (response.department_id !== departmentId) {
          setOfficers([]);
          loadErrors.push("The officer roster did not match the selected department.");
        } else {
          setOfficers(response.items.filter(
            officer =>
              officer.is_active &&
              officer.department_role === "OFFICER" &&
              officer.department_id === departmentId
          ));
        }
      } else {
        setOfficers([]);
        loadErrors.push(
          supervisorApiErrorMessage(
            roster.reason,
            "Unable to load eligible department officers."
          )
        );
      }

      if (loadErrors.length > 0) setError(loadErrors.join(" "));
      loadedDepartment.current = departmentId;
    } finally {
      if (requestId === loadRequest.current) {
        setInitialLoading(false);
        setRefreshing(false);
      }
    }
  }, [departmentId]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const metrics = useMemo(() => ({
    total: items.length,
    awaiting: items.filter(i => i.status === "SUBMITTED").length,
    assigned: items.filter(i => i.status === "ASSIGNED").length,
    inProgress: items.filter(i => i.status === "IN_PROGRESS").length,
    overdue: items.filter(i => i.is_overdue).length,
    officers: officers.length
  }), [items, officers]);

  const filteredItems = useMemo(() => {
    const needle = query.trim().toLowerCase();

    return items.filter(item => {
      const matchesStatus =
        statusFilter === "ALL" || item.status === statusFilter;

      const searchable = [
        item.tracking_number,
        item.category,
        item.taluka_name,
        item.active_assignment?.officer_display_name ?? ""
      ];

      const matchesSearch =
        !needle || searchable.some(value =>
          value.toLowerCase().includes(needle)
        );

      return matchesStatus && matchesSearch;
    });
  }, [items, query, statusFilter]);

  const availableOfficers = useMemo(() => {
    return officers
      .filter(officer =>
        selectedAction !== "REASSIGN" ||
        officer.membership_id !== selected?.active_assignment?.officer_membership_id
      )
      .sort((a, b) => a.total_active_count - b.total_active_count);
  }, [officers, selectedAction, selected]);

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
        setError(
          "No assignment action is currently permitted for this grievance."
        );
        return;
      }

      setSelected(detail.data);
      setSelectedAction(action);
      setSelectedOfficer("");
      setReason("");
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to verify permitted assignment actions."
        )
      );
    } finally {
      setOpeningId(null);
    }
  }

  function closeModal() {
    if (submitting) return;

    setSelected(null);
    setSelectedAction(null);
    setSelectedOfficer("");
    setReason("");
  }

  async function submit() {
    if (submittingRef.current) return;

    if (!selected || !selectedAction || !selectedOfficer) {
      setError("Select an eligible officer before continuing.");
      return;
    }

    if (
      selectedAction === "REASSIGN" &&
      reason.trim().length < 10
    ) {
      setError("Reassignment reason must contain at least 10 characters.");
      return;
    }

    if (
      selectedAction === "REASSIGN" &&
      selected.active_assignment?.officer_membership_id === selectedOfficer
    ) {
      setError("Choose a different officer for reassignment.");
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setError("");
    setSuccess("");

    try {
      // Recheck the latest grievance state before performing the action.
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

        setError(
          "The grievance state or permitted actions changed. Review the updated queue."
        );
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
        await staffApi.reassign(
          selected.grievance_id,
          {
            officer_membership_id: selectedOfficer,
            expected_version: detail.data.version,
            reason: reason.trim()
          },
          idempotencyKey
        );
      } else {
        await staffApi.assign(
          selected.grievance_id,
          {
            officer_membership_id: selectedOfficer,
            expected_version: detail.data.version,
            assignment_reason: reason.trim() || null
          },
          idempotencyKey
        );
      }

      setSuccess(
        currentAction === "REASSIGN"
          ? "Grievance successfully reassigned."
          : "Grievance successfully assigned."
      );

      setSelected(null);
      setSelectedAction(null);
      setSelectedOfficer("");
      setReason("");

      await load();
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(
          caught,
          "The assignment action could not be completed."
        )
      );
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <main className="supervisor-page assignment-command-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">WORKLOAD CONTROL</div>
          <h1>Assignment <span>Management</span></h1>
          <p>
            Manage grievance allocation and authorised officer reassignment.
          </p>
        </div>

        <button
          className="supervisor-button"
          onClick={() => void load()}
          disabled={refreshing}
        >
          <RefreshCw size={15} className={refreshing ? "assignment-spin" : ""}/>
          {refreshing ? "Refreshing..." : "Refresh"}
        </button>
      </header>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18}/>
          <span>{error}</span>
          <button onClick={() => setError("")}>Dismiss</button>
        </div>
      )}

      {success && (
        <div className="assignment-success-banner" role="status">
          <CheckCircle2 size={18}/>
          <span>{success}</span>
          <button onClick={() => setSuccess("")}>Dismiss</button>
        </div>
      )}

      <section className="assignment-overview-banner">
        <div className="assignment-overview-icon">
          <ShieldCheck size={25}/>
        </div>

        <div>
          <span>SUPERVISOR WORKSPACE</span>
          <h2>Department assignment control</h2>
          <p>
            Assignment actions are verified against current grievance
            permissions before submission.
          </p>
        </div>

        <div className="assignment-overview-count">
          <strong>{initialLoading ? "..." : metrics.officers}</strong>
          <span>Eligible officers</span>
        </div>
      </section>

      <section className="assignment-kpi-grid">

        <article className="assignment-kpi-card">
          <div className="assignment-kpi-icon blue">
            <ClipboardList size={19}/>
          </div>
          <span>Department records</span>
          <strong>{initialLoading ? "..." : metrics.total}</strong>
          <small>Loaded grievance queue</small>
        </article>

        <article className="assignment-kpi-card">
          <div className="assignment-kpi-icon amber">
            <Clock3 size={19}/>
          </div>
          <span>Awaiting assignment</span>
          <strong>{initialLoading ? "..." : metrics.awaiting}</strong>
          <small>Submitted grievances</small>
        </article>

        <article className="assignment-kpi-card">
          <div className="assignment-kpi-icon teal">
            <UserCheck size={19}/>
          </div>
          <span>Assigned</span>
          <strong>{initialLoading ? "..." : metrics.assigned}</strong>
          <small>Assigned workflow records</small>
        </article>

        <article className="assignment-kpi-card">
          <div className="assignment-kpi-icon red">
            <AlertTriangle size={19}/>
          </div>
          <span>Overdue</span>
          <strong>{initialLoading ? "..." : metrics.overdue}</strong>
          <small>Records past SLA</small>
        </article>

      </section>

      <section className="supervisor-panel assignment-register-panel">

        <div className="supervisor-panel-heading">
          <div>
            <h2>Grievance assignment register</h2>
            <p>
              {initialLoading
                ? "Loading authorised records..."
                : `${filteredItems.length} displayed Â· ${items.length} loaded records`}
            </p>
          </div>

          <div className="assignment-register-indicator">
            <span/>
            Department queue
          </div>
        </div>

        <div className="assignment-toolbar">

          <div className="assignment-search">
            <Search size={17}/>
            <input
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder="Search reference, category, taluka or officer..."
              aria-label="Search assignments"
            />
          </div>

          <label>
            <span>Workflow status</span>
            <select
              value={statusFilter}
              onChange={e => setStatusFilter(e.target.value as StatusFilter)}
            >
              <option value="ALL">All statuses</option>
              <option value="SUBMITTED">Submitted</option>
              <option value="ASSIGNED">Assigned</option>
              <option value="IN_PROGRESS">In progress</option>
              <option value="REOPENED">Reopened</option>
            </select>
          </label>

        </div>

        {!initialLoading && !refreshing && !error && officers.length === 0 && (
          <div className="supervisor-empty" role="status">
            <UserCheck size={24}/>
            <h3>No eligible officers available</h3>
            <p>
              The department roster returned no active officers. Assignment
              actions remain disabled until an eligible officer is available.
            </p>
          </div>
        )}

        {initialLoading ? (
          <div className="supervisor-loading-state">
            Loading grievance assignment records...
          </div>
        ) : error && items.length === 0 ? (
          <div className="supervisor-empty">
            <AlertTriangle size={25}/>
            <h3>Assignment records unavailable</h3>
            <p>Retry to load the authorised department queue.</p>
          </div>
        ) : filteredItems.length === 0 ? (
          <div className="supervisor-empty">
            <Search size={25}/>
            <h3>No matching grievances</h3>
            <p>Change the search term or workflow filter.</p>
          </div>
        ) : (
          <div className="supervisor-table-wrap">
            <table className="supervisor-table assignment-register-table">
              <thead>
                <tr>
                  <th>Grievance reference</th>
                  <th>Category / Location</th>
                  <th>Current officer</th>
                  <th>Priority</th>
                  <th>Workflow</th>
                  <th>Action</th>
                </tr>
              </thead>

              <tbody>
                {filteredItems.map(item => (
                  <tr key={item.grievance_id}>
                    <td>
                      <span className="supervisor-reference">
                        {item.tracking_number}
                      </span>
                    </td>

                    <td>
                      <div className="supervisor-table-title">
                        {supervisorCaseLabel(item)}
                      </div>
                      <div className="supervisor-table-sub">
                        {item.taluka_name}
                      </div>
                    </td>

                    <td>
                      <div className="assignment-current-officer">
                        <span/>
                        {item.active_assignment?.officer_display_name || "Unassigned"}
                      </div>
                    </td>

                    <td>
                      <span className={`supervisor-status priority-${item.priority.toLowerCase()}`}>
                        {item.priority}
                      </span>
                    </td>

                    <td>
                      <span className={`supervisor-status status-${item.status.toLowerCase()}`}>
                        {item.status.replace("_", " ")}
                      </span>
                    </td>

                    <td>
                      <button
                        className="supervisor-button assignment-review-button"
                        disabled={
                          refreshing ||
                          openingId !== null ||
                          submitting ||
                          officers.length === 0
                        }
                        onClick={() => void openAssignment(item)}
                      >
                        {openingId === item.grievance_id
                          ? "Checking..."
                          : item.active_assignment
                            ? "Review / Reassign"
                            : "Review / Assign"}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {!initialLoading && !error && filteredItems.length > 0 && (
          <footer className="assignment-register-footer">
            <span>{filteredItems.length} records displayed</span>
            <span>Actions require supervisor authorisation</span>
          </footer>
        )}

      </section>

      <div className="assignment-policy-note">
        <ShieldCheck size={16}/>
        <span>
          Assignment decisions remain under authorised human supervision.
          The system verifies current grievance state before processing actions.
        </span>
      </div>

      {selected && selectedAction && (
        <div
          className="supervisor-modal-backdrop assignment-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="assignment-modal-title"
        >
          <div className="supervisor-modal assignment-modal">

            <div className="supervisor-modal-header">
              <div>
                <div className="supervisor-eyebrow">SUPERVISOR AUTHORISATION</div>
                <h2 id="assignment-modal-title">
                  {selectedAction === "REASSIGN"
                    ? "Reassign grievance"
                    : "Assign grievance"}
                </h2>
              </div>

              <button
                className="supervisor-modal-close"
                aria-label="Close"
                disabled={submitting}
                onClick={closeModal}
              >
                <X size={19}/>
              </button>
            </div>

            <div className="supervisor-modal-body">

              <div className="assignment-modal-reference">
                <span>GRIEVANCE REFERENCE</span>
                <strong>{selected.tracking_number}</strong>
                <small>{supervisorCaseLabel(selected)}</small>
              </div>

              <label>
                Eligible officer
                <select
                  value={selectedOfficer}
                  onChange={e => setSelectedOfficer(e.target.value)}
                  disabled={submitting}
                >
                  <option value="">Select an eligible officer</option>

                  {availableOfficers.map(officer => (
                    <option
                      key={officer.membership_id}
                      value={officer.membership_id}
                    >
                      {officer.display_name || "Unnamed officer"} - {officer.total_active_count} active, {officer.active_assigned_count} assigned, {officer.active_in_progress_count} in progress, {officer.active_overdue_count} overdue
                    </option>
                  ))}
                </select>
              </label>

              {selectedAction === "REASSIGN" && (
                <div className="assignment-current-info">
                  <ArrowRightLeft size={16}/>
                  <span>
                    Current officer:{" "}
                    {selected.active_assignment?.officer_display_name || "Unassigned"}
                  </span>
                </div>
              )}

              <label>
                {selectedAction === "REASSIGN"
                  ? "Mandatory reassignment reason"
                  : "Assignment reason (optional)"}

                <textarea
                  value={reason}
                  onChange={e => setReason(e.target.value)}
                  maxLength={500}
                  minLength={selectedAction === "REASSIGN" ? 10 : undefined}
                  placeholder={
                    selectedAction === "REASSIGN"
                      ? "Explain why this grievance needs reassignment..."
                      : "Enter an assignment note if required..."
                  }
                  disabled={submitting}
                />

                <small>
                  {reason.length}/500 characters
                  {selectedAction === "REASSIGN" ? " Â· Minimum 10 characters" : ""}
                </small>
              </label>

              <div className="assignment-confirmation-note">
                <ShieldCheck size={17}/>
                <span>
                  The latest grievance state will be checked again
                  before this action is submitted.
                </span>
              </div>

            </div>

            <div className="supervisor-modal-footer">
              <button
                className="supervisor-button"
                onClick={closeModal}
                disabled={submitting}
              >
                Cancel
              </button>

              <button
                className="supervisor-button primary"
                onClick={() => void submit()}
                disabled={
                  submitting ||
                  !selectedOfficer ||
                  (selectedAction === "REASSIGN" && reason.trim().length < 10)
                }
              >
                {submitting
                  ? "Processing..."
                  : selectedAction === "REASSIGN"
                    ? "Confirm reassignment"
                    : "Confirm assignment"}
              </button>
            </div>

          </div>
        </div>
      )}

    </main>
  );
}

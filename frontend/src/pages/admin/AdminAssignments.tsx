import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, UserCheck, X } from "lucide-react";
import {
  adminApi,
  extractAdminApiError,
  type AdminGrievanceListItem,
} from "../../api/admin";
import {
  formatAdminDate,
  formatAdminDateTime,
  humanizeEnum,
  priorityBadgeTone,
  statusBadgeTone,
} from "./adminUi";
import "./admin-pages.css";

export default function AdminAssignments() {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<"unassigned" | "assigned" | "history">("unassigned");
  const [target, setTarget] = useState<AdminGrievanceListItem | null>(null);
  const [isReassign, setIsReassign] = useState(false);
  const [officerMemId, setOfficerMemId] = useState("");
  const [reason, setReason] = useState("");
  const [conflictVersion, setConflictVersion] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error" | "warning"; text: string } | null>(null);

  const overviewQuery = useQuery({
    queryKey: ["admin", "assignments"],
    queryFn: adminApi.getAssignmentsOverview,
  });

  const mutation = useMutation({
    mutationFn: () => {
      if (!target) throw new Error("No grievance selected");
      const versionToUse = conflictVersion ?? target.version;
      if (isReassign) {
        return adminApi.reassignGrievance(target.grievance_id, {
          officer_membership_id: officerMemId,
          reason: reason.trim(),
          expected_version: versionToUse,
        });
      }
      return adminApi.assignGrievance(target.grievance_id, {
        officer_membership_id: officerMemId,
        assignment_reason: reason.trim(),
        expected_version: versionToUse,
      });
    },
    onSuccess: async (res) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["admin", "assignments"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "dashboard"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "grievances"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "staff"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "audit-logs"] }),
      ]);
      setTarget(null);
      setConflictVersion(null);
      setReason("");
      setNotice({
        tone: "success",
        text: `${res.tracking_number} ${isReassign ? "reassigned" : "assigned"} to ${res.officer_display_name || "officer"} (v${res.version}). Original SLA preserved and audit logged.`,
      });
    },
    onError: async (error) => {
      const parsed = extractAdminApiError(error);
      if (parsed.status === 409 && target) {
        try {
          const latest = await adminApi.getGrievanceDetail(target.grievance_id);
          setConflictVersion(latest.grievance.version);
          setTarget(latest.grievance);
          setNotice({
            tone: "warning",
            text: `Version conflict detected. Refreshed to latest version (v${latest.grievance.version}). Review and click confirm again.`,
          });
          return;
        } catch {
          // Fall through to generic message.
        }
      }
      setNotice({ tone: "error", text: parsed.message });
    },
  });

  const openModal = (g: AdminGrievanceListItem, reassign: boolean) => {
    setTarget(g);
    setIsReassign(reassign);
    setConflictVersion(g.version);
    setReason("");
    const deptOfficers = (overviewQuery.data?.officer_workloads ?? [])
      .filter((o) => o.department_id === g.department_id && o.membership_id !== g.assigned_officer_membership_id)
      .sort((a, b) => a.active_count - b.active_count || a.overdue_count - b.overdue_count);
    setOfficerMemId(deptOfficers[0]?.membership_id ?? "");
    setNotice(null);
  };

  const data = overviewQuery.data;
  const rows = tab === "unassigned" ? data?.unassigned_grievances ?? [] : data?.assigned_grievances ?? [];
  const deptEligible = target
    ? (data?.officer_workloads ?? [])
        .filter((o) => o.department_id === target.department_id && (!isReassign || o.membership_id !== target.assigned_officer_membership_id))
        .sort((a, b) => a.active_count - b.active_count || a.overdue_count - b.overdue_count)
    : [];

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">WORKLOAD BALANCING &amp; ROUTING</div>
          <h1>Assignments &amp; Reassignments</h1>
          <p>
            Assign unassigned filings and rebalance workload using live officer capacity with optimistic concurrency protection.
          </p>
        </div>
        <button
          type="button"
          className="admin-btn"
          disabled={overviewQuery.isFetching}
          onClick={() => void overviewQuery.refetch()}
        >
          <RefreshCw size={14} className={overviewQuery.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>{notice.text}</span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>Dismiss</button>
        </div>
      )}

      <div className="admin-two-col">
        <section className="admin-card">
          <div className="admin-tabs">
            <button type="button" className={`admin-tab ${tab === "unassigned" ? "active" : ""}`} onClick={() => setTab("unassigned")}>
              Unassigned ({data?.unassigned_count ?? 0})
            </button>
            <button type="button" className={`admin-tab ${tab === "assigned" ? "active" : ""}`} onClick={() => setTab("assigned")}>
              Currently Assigned ({data?.assigned_count ?? 0})
            </button>
            <button type="button" className={`admin-tab ${tab === "history" ? "active" : ""}`} onClick={() => setTab("history")}>
              Recent History ({data?.recent_reassignments.length ?? 0})
            </button>
          </div>

          {overviewQuery.isLoading ? (
            <div className="admin-loading">Loading queues and officer workloads...</div>
          ) : overviewQuery.isError ? (
            <div className="admin-empty">{extractAdminApiError(overviewQuery.error).message}</div>
          ) : tab === "history" ? (
            (data?.recent_reassignments.length ?? 0) === 0 ? (
              <div className="admin-empty">No assignment history recorded yet.</div>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Officer</th>
                      <th>Dept</th>
                      <th>Assigned By</th>
                      <th>When</th>
                      <th>Status</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data!.recent_reassignments.map((h) => (
                      <tr key={h.assignment_id}>
                        <td><strong>{h.officer_name || h.officer_membership_id.slice(0, 8)}</strong></td>
                        <td>{h.department_id}</td>
                        <td><span className={`admin-badge ${h.assigned_by_role === "ADMIN" ? "purple" : "blue"}`}>{h.assigned_by_label}</span></td>
                        <td>{formatAdminDateTime(h.assigned_at)}</td>
                        <td><span className={`admin-badge ${h.is_active ? "green" : "slate"}`}>{h.is_active ? "Active" : "Ended"}</span></td>
                        <td>{h.assignment_reason || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          ) : rows.length === 0 ? (
            <div className="admin-empty">No {tab} grievances available.</div>
          ) : (
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Tracking #</th>
                    <th>Title</th>
                    <th>Dept</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>SLA</th>
                    <th>Officer</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((g) => (
                    <tr key={g.grievance_id}>
                      <td><Link className="admin-mono" to={`/admin/grievances/${g.grievance_id}`}>{g.tracking_number}</Link></td>
                      <td>{g.title}</td>
                      <td>{g.department_id}</td>
                      <td><span className={`admin-badge ${priorityBadgeTone(g.priority)}`}>{g.priority}</span></td>
                      <td><span className={`admin-badge ${statusBadgeTone(g.status)}`}>{humanizeEnum(g.status)}</span></td>
                      <td style={{ color: g.is_overdue ? "#b42318" : undefined }}>{formatAdminDate(g.sla_due_at)}</td>
                      <td>{g.assigned_officer_name || "—"}</td>
                      <td>
                        <button
                          type="button"
                          className={`admin-btn compact ${tab === "unassigned" ? "teal" : ""}`}
                          onClick={() => openModal(g, tab === "assigned")}
                        >
                          <UserCheck size={13} /> {tab === "unassigned" ? "Assign" : "Reassign"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="admin-card">
          <div className="admin-card-header">
            <div>
              <h2>Officer Capacity</h2>
              <p>Lowest active workload first</p>
            </div>
          </div>
          {(data?.officer_workloads.length ?? 0) === 0 ? (
            <div className="admin-empty">
              No active officers configured. <Link className="admin-link" to="/admin/staff">Assign officers &rarr;</Link>
            </div>
          ) : (
            <div className="admin-card-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {data!.officer_workloads.map((o) => (
                <div key={o.membership_id} style={{ padding: "10px 12px", border: "1px solid #e6edf5", borderRadius: 8, background: "#f8fafc" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <strong style={{ fontSize: 12.5 }}>{o.display_name}</strong>
                    <span className="admin-badge teal">{o.department_id}</span>
                  </div>
                  <div className="admin-subtext" style={{ marginTop: 4 }}>
                    {o.active_count} active &bull; {o.overdue_count} overdue &bull; {o.resolved_count} resolved
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {target && (
        <div className="admin-modal-backdrop" role="dialog" aria-modal="true" aria-label={isReassign ? "Reassign grievance" : "Assign grievance"}>
          <div className="admin-modal">
            <div className="admin-modal-header">
              <h3>{isReassign ? "Reassign Grievance" : "Assign Grievance"} &bull; {target.tracking_number}</h3>
              <button type="button" className="admin-btn compact" onClick={() => setTarget(null)}><X size={14} /></button>
            </div>
            <div className="admin-modal-body">
              <div className="admin-detail-grid">
                <div className="admin-detail-item">
                  <span>Department</span>
                  <strong>{target.department_name || target.department_id}</strong>
                </div>
                <div className="admin-detail-item">
                  <span>Version / Original SLA</span>
                  <strong>v{conflictVersion ?? target.version} &bull; {formatAdminDate(target.sla_due_at)}</strong>
                </div>
              </div>

              {deptEligible.length === 0 ? (
                <div className="admin-alert warning">
                  <span>
                    No other active OFFICER memberships exist in <strong>{target.department_id}</strong>.{" "}
                    <Link className="admin-link" to="/admin/staff">Add an officer in Staff Management &rarr;</Link>
                  </span>
                </div>
              ) : (
                <div className="admin-field">
                  <label htmlFor="assign-officer-select">Eligible Officer (recommended order)</label>
                  <select
                    id="assign-officer-select"
                    className="admin-select"
                    value={officerMemId}
                    onChange={(e) => setOfficerMemId(e.target.value)}
                  >
                    {deptEligible.map((o, idx) => (
                      <option key={o.membership_id} value={o.membership_id}>
                        {o.display_name} — {o.active_count} active, {o.overdue_count} overdue{idx === 0 ? " (Recommended)" : ""}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="admin-field">
                <label htmlFor="assign-grievance-reason">Assignment Reason (required)</label>
                <textarea
                  id="assign-grievance-reason"
                  className="admin-textarea"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Provide official reason for assignment or reassignment"
                />
              </div>
            </div>
            <div className="admin-modal-footer">
              <button type="button" className="admin-btn" onClick={() => setTarget(null)}>Cancel</button>
              <button
                type="button"
                className="admin-btn teal"
                disabled={!officerMemId || reason.trim().length < 5 || mutation.isPending}
                onClick={() => mutation.mutate()}
              >
                {mutation.isPending ? "Saving..." : isReassign ? "Confirm Reassignment" : "Confirm Assignment"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

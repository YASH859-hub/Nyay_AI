import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightLeft, CheckCircle2, GitBranch, History, Lock, Plus, RefreshCw } from "lucide-react";
import {
  adminApi,
  extractAdminApiError,
  type AdminTaskItem,
  type TaskTransferHistoryItem,
} from "../../api/admin";
import { formatAdminDate, formatAdminDateTime, humanizeEnum, statusBadgeTone } from "./adminUi";
import "./admin-pages.css";

export default function AdminTasks() {
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [notice, setNotice] = useState<{ tone: "success" | "warning" | "error"; text: string } | null>(null);

  // Create task form state
  const [grievanceId, setGrievanceId] = useState("");
  const [taskKey, setTaskKey] = useState("");
  const [title, setTitle] = useState("");
  const [departmentId, setDepartmentId] = useState("D002");
  const [ownerUserId, setOwnerUserId] = useState("");
  const [deadlineDays, setDeadlineDays] = useState("3");
  const [prerequisiteTaskId, setPrerequisiteTaskId] = useState("");

  // Inline action modal/panel state
  const [completingTask, setCompletingTask] = useState<AdminTaskItem | null>(null);
  const [completionSummary, setCompletionSummary] = useState("");

  const [transferringTask, setTransferringTask] = useState<AdminTaskItem | null>(null);
  const [transferDeptId, setTransferDeptId] = useState("D002");
  const [transferOwnerId, setTransferOwnerId] = useState("");
  const [transferReason, setTransferReason] = useState("");

  const [historyTask, setHistoryTask] = useState<AdminTaskItem | null>(null);
  const [historyRows, setHistoryRows] = useState<TaskTransferHistoryItem[] | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);

  const query = useQuery({
    queryKey: ["admin", "tasks", page],
    queryFn: () => adminApi.listTasks({ page, page_size: 25 }),
  });

  const grievancesQuery = useQuery({
    queryKey: ["admin", "tasks-grievances-lookup"],
    queryFn: () => adminApi.listGrievances({ page: 1, page_size: 50 }),
  });

  const departmentsQuery = useQuery({
    queryKey: ["admin", "tasks-departments-lookup"],
    queryFn: () => adminApi.listDepartments(),
  });

  const staffQuery = useQuery({
    queryKey: ["admin", "tasks-staff-lookup"],
    queryFn: () => adminApi.listStaff({ page: 1, page_size: 100, is_active: true }),
  });

  const d = query.data;
  const allTasks = d?.items ?? [];
  const grievances = grievancesQuery.data?.items ?? [];
  const departments = departmentsQuery.data ?? [];
  const staffMembers = staffQuery.data?.items ?? [];

  const officersForDept = (dept: string) =>
    staffMembers.filter((s) =>
      s.is_active &&
      s.memberships.some((m) => m.is_active && m.department_id === dept),
    );

  const createDeptOfficers = useMemo(
    () => officersForDept(departmentId),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [staffMembers, departmentId],
  );

  const transferDeptOfficers = useMemo(
    () => officersForDept(transferDeptId),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [staffMembers, transferDeptId],
  );

  const sameGrievanceTasks = useMemo(
    () => allTasks.filter((t) => grievanceId && t.grievance_id === grievanceId),
    [allTasks, grievanceId],
  );

  const effectiveCreateOwner =
    ownerUserId && createDeptOfficers.some((o) => o.user_id === ownerUserId)
      ? ownerUserId
      : createDeptOfficers[0]?.user_id ?? "";

  const effectiveTransferOwner =
    transferOwnerId && transferDeptOfficers.some((o) => o.user_id === transferOwnerId)
      ? transferOwnerId
      : transferDeptOfficers[0]?.user_id ?? "";

  const createMutation = useMutation({
    mutationFn: () => {
      if (!grievanceId) throw new Error("Select a grievance first.");
      if (!taskKey.trim() || !title.trim()) throw new Error("Enter a task key and title.");
      if (!effectiveCreateOwner) throw new Error(`No active staff member found in ${departmentId}.`);
      const days = Math.max(1, Number.parseInt(deadlineDays, 10) || 3);
      const deadlineIso = new Date(Date.now() + days * 86400000).toISOString();
      return adminApi.createDepartmentTask(grievanceId, {
        task_key: taskKey.trim(),
        title: title.trim(),
        department_id: departmentId,
        owner_user_id: effectiveCreateOwner,
        deadline_at: deadlineIso,
        is_required: true,
        prerequisite_task_ids: prerequisiteTaskId ? [prerequisiteTaskId] : [],
      });
    },
    onSuccess: async (res) => {
      setTaskKey("");
      setTitle("");
      setPrerequisiteTaskId("");
      await queryClient.invalidateQueries({ queryKey: ["admin", "tasks"] });
      setNotice({
        tone: "success",
        text: `Created task "${res.task_key}" (${res.department_id}) with status ${humanizeEnum(res.status)}.`,
      });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const completeMutation = useMutation({
    mutationFn: () => {
      if (!completingTask) throw new Error("No task selected.");
      if (!completionSummary.trim()) throw new Error("Enter a brief completion summary.");
      return adminApi.completeDepartmentTask(completingTask.task_id, completionSummary.trim());
    },
    onSuccess: async (res) => {
      setCompletingTask(null);
      setCompletionSummary("");
      await queryClient.invalidateQueries({ queryKey: ["admin", "tasks"] });
      const unblockedNote =
        res.unblocked_task_ids.length > 0
          ? ` Automatically unblocked ${res.unblocked_task_ids.length} dependent task(s)!`
          : "";
      setNotice({
        tone: "success",
        text: `Completed task "${res.task.task_key}" (${res.task.department_id}).${unblockedNote}`,
      });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const transferMutation = useMutation({
    mutationFn: () => {
      if (!transferringTask) throw new Error("No task selected.");
      if (!effectiveTransferOwner) throw new Error(`No active staff member found in ${transferDeptId}.`);
      if (!transferReason.trim()) throw new Error("Enter a transfer reason.");
      return adminApi.transferDepartmentTask(transferringTask.task_id, {
        to_department_id: transferDeptId,
        new_owner_user_id: effectiveTransferOwner,
        reason: transferReason.trim(),
      });
    },
    onSuccess: async (res) => {
      setTransferringTask(null);
      setTransferReason("");
      await queryClient.invalidateQueries({ queryKey: ["admin", "tasks"] });
      if (res.loop_detected || res.task.transfers_locked) {
        setNotice({
          tone: "warning",
          text: `HAND-OFF LOOP DETECTED on "${res.task.task_key}"! Transfers are now LOCKED (${humanizeEnum(res.task.status)}) and escalated to ${res.task.responsible_department_id ?? "Senior Oversight"} for human intervention.`,
        });
      } else {
        setNotice({
          tone: "success",
          text: `Transferred "${res.task.task_key}" to ${res.task.department_id}. Transfer again without progress back to a prior department to test loop lock.`,
        });
      }
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  const openHistory = async (task: AdminTaskItem) => {
    setHistoryTask(task);
    setHistoryRows(null);
    setHistoryLoading(true);
    try {
      const items = await adminApi.getTaskTransferHistory(task.task_id);
      setHistoryRows(items);
    } catch (err) {
      setNotice({ tone: "error", text: extractAdminApiError(err).message });
      setHistoryTask(null);
    } finally {
      setHistoryLoading(false);
    }
  };

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">E03 &bull; MULTI-DEPARTMENT COORDINATION</div>
          <h1>Interdepartmental Tasks</h1>
          <p>Create linked departmental task DAGs, enforce blocked prerequisites, complete tasks to auto-unblock dependents, and verify hand-off loop locks.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>{notice.text}</span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      {d && !d.table_available && (
        <div className="admin-alert warning">
          <span>Extension 03 table (`app.grievance_department_tasks`, Migration 014) is not yet available in this database.</span>
        </div>
      )}

      {d && (
        <section className="admin-kpi-grid">
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Total Tasks</span><span className="admin-kpi-icon navy"><GitBranch size={16} /></span></div>
            <div className="admin-kpi-value">{d.total_items}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Blocked / Escalated</span><span className="admin-kpi-icon amber"><GitBranch size={16} /></span></div>
            <div className="admin-kpi-value">{d.blocked_count}</div>
          </div>
          <div className="admin-kpi-card">
            <div className="admin-kpi-top"><span>Loop-Locked Transfers</span><span className="admin-kpi-icon red"><Lock size={16} /></span></div>
            <div className="admin-kpi-value">{d.loop_locked_count}</div>
          </div>
        </section>
      )}

      <section className="admin-card">
        <div className="admin-card-header">
          <div>
            <h2><Plus size={15} style={{ verticalAlign: "text-bottom", marginRight: 6 }} />Create Linked Departmental Task</h2>
            <p>Link multiple departments under one grievance and optionally block a task until a prerequisite finishes</p>
          </div>
        </div>
        <div className="admin-card-body">
          <div className="admin-detail-grid">
            <div className="admin-field">
              <label htmlFor="e03-grievance">Parent Grievance</label>
              <select
                id="e03-grievance"
                className="admin-input"
                value={grievanceId}
                onChange={(e) => {
                  setGrievanceId(e.target.value);
                  setPrerequisiteTaskId("");
                }}
              >
                <option value="">-- Select grievance --</option>
                {grievances.map((g) => (
                  <option key={g.grievance_id} value={g.grievance_id}>
                    {g.tracking_number} — {g.title.slice(0, 55)}
                  </option>
                ))}
              </select>
            </div>
            <div className="admin-field">
              <label htmlFor="e03-task-key">Task Key</label>
              <input
                id="e03-task-key"
                className="admin-input"
                value={taskKey}
                onChange={(e) => setTaskKey(e.target.value)}
                placeholder="e.g., pipe-repair-d002"
              />
            </div>
            <div className="admin-field">
              <label htmlFor="e03-title">Task Title</label>
              <input
                id="e03-title"
                className="admin-input"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g., Shut off valve and repair burst water pipe"
              />
            </div>
            <div className="admin-field">
              <label htmlFor="e03-dept">Owner Department</label>
              <select
                id="e03-dept"
                className="admin-input"
                value={departmentId}
                onChange={(e) => {
                  setDepartmentId(e.target.value);
                  setOwnerUserId("");
                }}
              >
                {departments.length === 0 ? (
                  <>
                    <option value="D001">D001 — Public Works Department</option>
                    <option value="D002">D002 — Water Supply Department</option>
                    <option value="D005">D005 — Electricity Distribution Department</option>
                  </>
                ) : (
                  departments.map((dept) => (
                    <option key={dept.department_id} value={dept.department_id}>
                      {dept.department_id} — {dept.department_name}
                    </option>
                  ))
                )}
              </select>
            </div>
            <div className="admin-field">
              <label htmlFor="e03-owner">Assigned Officer ({createDeptOfficers.length} active)</label>
              <select
                id="e03-owner"
                className="admin-input"
                value={effectiveCreateOwner}
                onChange={(e) => setOwnerUserId(e.target.value)}
              >
                {createDeptOfficers.length === 0 ? (
                  <option value="">No active officer in {departmentId}</option>
                ) : (
                  createDeptOfficers.map((o) => (
                    <option key={o.user_id} value={o.user_id}>
                      {o.display_name || o.user_id.slice(0, 8)} ({o.memberships.find((m) => m.department_id === departmentId)?.department_role ?? "STAFF"})
                    </option>
                  ))
                )}
              </select>
            </div>
            <div className="admin-field">
              <label htmlFor="e03-prereq">Blocked By Prerequisite (Optional)</label>
              <select
                id="e03-prereq"
                className="admin-input"
                value={prerequisiteTaskId}
                onChange={(e) => setPrerequisiteTaskId(e.target.value)}
              >
                <option value="">None (starts READY immediately)</option>
                {sameGrievanceTasks.map((t) => (
                  <option key={t.task_id} value={t.task_id}>
                    {t.task_key} ({t.department_id} · {humanizeEnum(t.status)})
                  </option>
                ))}
              </select>
            </div>
            <div className="admin-field">
              <label htmlFor="e03-days">SLA Deadline (Days from now)</label>
              <input
                id="e03-days"
                type="number"
                min={1}
                max={30}
                className="admin-input"
                value={deadlineDays}
                onChange={(e) => setDeadlineDays(e.target.value)}
              />
            </div>
          </div>
          <div style={{ marginTop: 14 }}>
            <button
              type="button"
              className="admin-btn primary"
              disabled={!grievanceId || !taskKey.trim() || !title.trim() || !effectiveCreateOwner || createMutation.isPending}
              onClick={() => createMutation.mutate()}
            >
              <Plus size={14} /> {createMutation.isPending ? "Creating..." : "Create Linked Task"}
            </button>
          </div>
        </div>
      </section>

      {completingTask && (
        <section className="admin-card">
          <div className="admin-card-header">
            <div>
              <h2>Complete Task: <code>{completingTask.task_key}</code> ({completingTask.department_id})</h2>
              <p>Completing a prerequisite task automatically unblocks any waiting dependent tasks</p>
            </div>
            <button type="button" className="admin-btn compact" onClick={() => setCompletingTask(null)}>Cancel</button>
          </div>
          <div className="admin-card-body">
            <div className="admin-field">
              <label htmlFor="e03-complete-summary">Completion Summary</label>
              <input
                id="e03-complete-summary"
                className="admin-input"
                value={completionSummary}
                onChange={(e) => setCompletionSummary(e.target.value)}
                placeholder="e.g., Burst pipe repaired and pressure-tested; road pit ready for PWD backfill."
              />
            </div>
            <div style={{ marginTop: 12 }}>
              <button
                type="button"
                className="admin-btn teal"
                disabled={!completionSummary.trim() || completeMutation.isPending}
                onClick={() => completeMutation.mutate()}
              >
                <CheckCircle2 size={14} /> {completeMutation.isPending ? "Completing..." : "Confirm Complete"}
              </button>
            </div>
          </div>
        </section>
      )}

      {transferringTask && (
        <section className="admin-card">
          <div className="admin-card-header">
            <div>
              <h2>Transfer Task: <code>{transferringTask.task_key}</code> (From {transferringTask.department_id})</h2>
              <p>Returning an unchanged task A &rarr; B &rarr; A without progress halts the loop, locks transfers, and alerts senior oversight</p>
            </div>
            <button type="button" className="admin-btn compact" onClick={() => setTransferringTask(null)}>Cancel</button>
          </div>
          <div className="admin-card-body">
            <div className="admin-detail-grid">
              <div className="admin-field">
                <label htmlFor="e03-tr-dept">Target Department</label>
                <select
                  id="e03-tr-dept"
                  className="admin-input"
                  value={transferDeptId}
                  onChange={(e) => {
                    setTransferDeptId(e.target.value);
                    setTransferOwnerId("");
                  }}
                >
                  {departments.map((dept) => (
                    <option key={dept.department_id} value={dept.department_id}>
                      {dept.department_id} — {dept.department_name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="admin-field">
                <label htmlFor="e03-tr-owner">New Officer</label>
                <select
                  id="e03-tr-owner"
                  className="admin-input"
                  value={effectiveTransferOwner}
                  onChange={(e) => setTransferOwnerId(e.target.value)}
                >
                  {transferDeptOfficers.length === 0 ? (
                    <option value="">No active officer in {transferDeptId}</option>
                  ) : (
                    transferDeptOfficers.map((o) => (
                      <option key={o.user_id} value={o.user_id}>
                        {o.display_name || o.user_id.slice(0, 8)}
                      </option>
                    ))
                  )}
                </select>
              </div>
              <div className="admin-field">
                <label htmlFor="e03-tr-reason">Transfer Reason</label>
                <input
                  id="e03-tr-reason"
                  className="admin-input"
                  value={transferReason}
                  onChange={(e) => setTransferReason(e.target.value)}
                  placeholder="e.g., Returning task to Water Supply / PWD"
                />
              </div>
            </div>
            <div style={{ marginTop: 12 }}>
              <button
                type="button"
                className="admin-btn primary"
                disabled={!effectiveTransferOwner || !transferReason.trim() || transferMutation.isPending}
                onClick={() => transferMutation.mutate()}
              >
                <ArrowRightLeft size={14} /> {transferMutation.isPending ? "Transferring..." : "Confirm Transfer"}
              </button>
            </div>
          </div>
        </section>
      )}

      {historyTask && (
        <section className="admin-card">
          <div className="admin-card-header">
            <div>
              <h2>Transfer History: <code>{historyTask.task_key}</code></h2>
              <p>Complete immutable hand-off audit trail</p>
            </div>
            <button type="button" className="admin-btn compact" onClick={() => setHistoryTask(null)}>Close</button>
          </div>
          {historyLoading ? (
            <div className="admin-loading">Loading transfer history...</div>
          ) : !historyRows || historyRows.length === 0 ? (
            <div className="admin-empty">No transfers recorded for this task yet.</div>
          ) : (
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>When</th>
                    <th>Type</th>
                    <th>Route</th>
                    <th>Progress?</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {historyRows.map((h) => (
                    <tr key={h.id}>
                      <td>{formatAdminDateTime(h.created_at)}</td>
                      <td><span className="admin-badge blue">{humanizeEnum(h.entry_type)}</span></td>
                      <td className="admin-mono">{h.from_department_id} &rarr; {h.to_department_id}</td>
                      <td>{h.had_progress_since_previous_transfer ? "Yes" : "No"}</td>
                      <td>{h.reason_redacted}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading interdepartmental tasks...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (d?.items.length ?? 0) === 0 ? (
          <div className="admin-empty">No interdepartmental tasks recorded yet. Use the form above to create linked tasks.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Task Key</th>
                  <th>Grievance</th>
                  <th>Title (Redacted)</th>
                  <th>Dept</th>
                  <th>Status</th>
                  <th>Loop Lock</th>
                  <th>Deadline</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {d!.items.map((t) => (
                  <tr key={t.task_id}>
                    <td className="admin-mono">{t.task_key}</td>
                    <td><Link className="admin-mono" to={`/admin/grievances/${t.grievance_id}`}>{t.tracking_number || t.grievance_id.slice(0, 8)}</Link></td>
                    <td>{t.title_redacted}</td>
                    <td className="admin-mono">{t.department_id}</td>
                    <td><span className={`admin-badge ${statusBadgeTone(t.status)}`}>{humanizeEnum(t.status)}</span></td>
                    <td>{t.transfers_locked ? <span className="admin-badge red"><Lock size={11} /> Locked</span> : <span className="admin-badge green">Open</span>}</td>
                    <td>{formatAdminDate(t.deadline_at)}</td>
                    <td>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {(t.status === "READY" || t.status === "IN_PROGRESS") && (
                          <button
                            type="button"
                            className="admin-btn compact teal"
                            onClick={() => {
                              setCompletingTask(t);
                              setTransferringTask(null);
                              setCompletionSummary("");
                            }}
                          >
                            <CheckCircle2 size={12} /> Complete
                          </button>
                        )}
                        {t.status !== "COMPLETED" && !t.transfers_locked && (
                          <button
                            type="button"
                            className="admin-btn compact"
                            onClick={() => {
                              setTransferringTask(t);
                              setCompletingTask(null);
                              setTransferDeptId(t.department_id === "D001" ? "D002" : "D001");
                              setTransferOwnerId("");
                              setTransferReason("");
                            }}
                          >
                            <ArrowRightLeft size={12} /> Transfer
                          </button>
                        )}
                        <button
                          type="button"
                          className="admin-btn compact"
                          onClick={() => void openHistory(t)}
                        >
                          <History size={12} /> History
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {d && d.total_pages > 1 && (
          <div className="admin-pagination">
            <button type="button" className="admin-btn compact" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
            <span>Page {d.page} of {d.total_pages}</span>
            <button type="button" className="admin-btn compact" disabled={page >= d.total_pages} onClick={() => setPage((p) => p + 1)}>Next</button>
          </div>
        )}
      </section>
    </div>
  );
}

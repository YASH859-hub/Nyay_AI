import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Edit3, Plus, ShieldCheck, UserCheck, UserX, X } from "lucide-react";
import {
  adminApi,
  extractAdminApiError,
  type AdminMembershipItem,
  type AdminStaffSummaryItem,
  type DepartmentRole,
} from "../../api/admin";
import { formatAdminDateTime } from "./adminUi";
import "./admin-pages.css";

export default function AdminStaffManagement() {
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const [search, setSearch] = useState("");
  const [departmentFilter, setDepartmentFilter] = useState("");
  const [roleFilter, setRoleFilter] = useState(searchParams.get("role") || "");
  const [activeFilter, setActiveFilter] = useState(searchParams.get("is_active") || "");
  const [page, setPage] = useState(1);

  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [selectedStaff, setSelectedStaff] = useState<AdminStaffSummaryItem | null>(null);

  // Assign Role Modal state (server-side search + pagination + selection retention)
  const [assignModalOpen, setAssignModalOpen] = useState(false);
  const [assignUserId, setAssignUserId] = useState("");
  const [selectedTargetAccount, setSelectedTargetAccount] = useState<AdminStaffSummaryItem | null>(null);
  const [modalSearch, setModalSearch] = useState("");
  const [modalPage, setModalPage] = useState(1);
  const [assignDeptId, setAssignDeptId] = useState("");
  const [assignRole, setAssignRole] = useState<DepartmentRole>("OFFICER");
  const [assignActive, setAssignActive] = useState(true);
  const [assignReason, setAssignReason] = useState("");
  const [assignConfirmStep, setAssignConfirmStep] = useState(false);

  // Edit Membership Modal state
  const [editMemTarget, setEditMemTarget] = useState<{
    staff: AdminStaffSummaryItem;
    membership: AdminMembershipItem;
  } | null>(null);
  const [editDeptId, setEditDeptId] = useState("");
  const [editRole, setEditRole] = useState<DepartmentRole>("OFFICER");
  const [editActive, setEditActive] = useState(true);
  const [editReason, setEditReason] = useState("");

  // Toggle Account Status Modal state
  const [statusTarget, setStatusTarget] = useState<AdminStaffSummaryItem | null>(null);
  const [statusReason, setStatusReason] = useState("");

  const departmentsQuery = useQuery({
    queryKey: ["admin", "departments"],
    queryFn: adminApi.listDepartments,
  });

  const staffQuery = useQuery({
    queryKey: ["admin", "staff", page, search, departmentFilter, roleFilter, activeFilter],
    queryFn: () =>
      adminApi.listStaff({
        page,
        page_size: 20,
        search: search.trim() || undefined,
        department_id: departmentFilter || undefined,
        role: roleFilter || undefined,
        is_active:
          activeFilter === "true" ? true : activeFilter === "false" ? false : undefined,
      }),
  });

  const eligibleAccountsQuery = useQuery({
    queryKey: ["admin", "staff-eligible-modal", modalPage, modalSearch],
    queryFn: () =>
      adminApi.listStaff({
        page: modalPage,
        page_size: 20,
        search: modalSearch.trim() || undefined,
        is_active: true,
      }),
    enabled: assignModalOpen,
  });

  const invalidateStaff = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["admin", "staff"] }),
      queryClient.invalidateQueries({ queryKey: ["admin", "staff-eligible-modal"] }),
      queryClient.invalidateQueries({ queryKey: ["admin", "dashboard"] }),
      queryClient.invalidateQueries({ queryKey: ["admin", "departments"] }),
      queryClient.invalidateQueries({ queryKey: ["admin", "audit-logs"] }),
      queryClient.invalidateQueries({ queryKey: ["admin", "assignments"] }),
    ]);
  };

  const createMembershipMutation = useMutation({
    mutationFn: () =>
      adminApi.createMembership(assignUserId, {
        department_id: assignDeptId,
        department_role: assignRole,
        is_active: assignActive,
        reason: assignReason.trim(),
      }),
    onSuccess: async (updated) => {
      await invalidateStaff();
      setAssignModalOpen(false);
      setAssignConfirmStep(false);
      setAssignReason("");
      setNotice({
        tone: "success",
        text: `Assigned ${assignRole} role in ${assignDeptId} to ${updated.display_name || updated.user_id}. Audit event recorded.`,
      });
    },
    onError: (error) => {
      setAssignConfirmStep(false);
      setNotice({ tone: "error", text: extractAdminApiError(error).message });
    },
  });

  const updateMembershipMutation = useMutation({
    mutationFn: () => {
      if (!editMemTarget) throw new Error("No membership selected");
      return adminApi.updateMembership(
        editMemTarget.staff.user_id,
        editMemTarget.membership.membership_id,
        {
          department_id: editDeptId,
          department_role: editRole,
          is_active: editActive,
          reason: editReason.trim(),
        },
      );
    },
    onSuccess: async (updated) => {
      await invalidateStaff();
      setSelectedStaff(updated);
      setEditMemTarget(null);
      setEditReason("");
      setNotice({
        tone: "success",
        text: "Department membership updated and audit event recorded.",
      });
    },
    onError: (error) => {
      setNotice({ tone: "error", text: extractAdminApiError(error).message });
    },
  });

  const updateStatusMutation = useMutation({
    mutationFn: () => {
      if (!statusTarget) throw new Error("No account selected");
      return adminApi.updateStaffStatus(statusTarget.user_id, {
        is_active: !statusTarget.is_active,
        reason: statusReason.trim(),
      });
    },
    onSuccess: async (updated) => {
      await invalidateStaff();
      setSelectedStaff(updated);
      setStatusTarget(null);
      setStatusReason("");
      setNotice({
        tone: "success",
        text: `Account status changed to ${updated.is_active ? "ACTIVE" : "INACTIVE"}. Audit event recorded.`,
      });
    },
    onError: (error) => {
      setNotice({ tone: "error", text: extractAdminApiError(error).message });
    },
  });

  const openAssignModal = (presetUserId = "") => {
    setAssignUserId(presetUserId);
    const presetObj =
      (staffQuery.data?.items ?? []).find((u) => u.user_id === presetUserId) ?? null;
    setSelectedTargetAccount(presetObj);
    setModalSearch("");
    setModalPage(1);
    setAssignDeptId(departmentsQuery.data?.[0]?.department_id || "");
    setAssignRole("OFFICER");
    setAssignActive(true);
    setAssignReason("");
    setAssignConfirmStep(false);
    setAssignModalOpen(true);
    setNotice(null);
  };

  const openEditMembership = (staff: AdminStaffSummaryItem, membership: AdminMembershipItem) => {
    setEditMemTarget({ staff, membership });
    setEditDeptId(membership.department_id);
    setEditRole(membership.department_role);
    setEditActive(membership.is_active);
    setEditReason("");
    setNotice(null);
  };

  const eligibleAccounts = (eligibleAccountsQuery.data?.items ?? []).filter(
    (u) => u.platform_role !== "ADMIN" && u.is_active,
  );
  const staffItems = staffQuery.data?.items ?? [];

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">IDENTITY &amp; ACCESS GOVERNANCE</div>
          <h1>Staff Management</h1>
          <p>
            Assign Officer or Supervisor roles to eligible accounts, manage multi-department memberships, transfer departments, and monitor active workloads.
          </p>
        </div>
        <div className="admin-header-actions">
          <button type="button" className="admin-btn teal" onClick={() => openAssignModal()}>
            <Plus size={15} /> Assign Officer / Supervisor Role
          </button>
        </div>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>
            {notice.text}{" "}
            {notice.tone === "error" && notice.text.toLowerCase().includes("reassign") && (
              <Link className="admin-link" to="/admin/assignments">Go to Assignments &rarr;</Link>
            )}
          </span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      <section className="admin-card">
        <div className="admin-toolbar">
          <input
            type="search"
            className="admin-input admin-search-input"
            placeholder="Search by name, UUID, or department..."
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
          />
          <select
            className="admin-select"
            value={departmentFilter}
            onChange={(e) => { setDepartmentFilter(e.target.value); setPage(1); }}
            aria-label="Filter by department"
          >
            <option value="">All departments</option>
            {(departmentsQuery.data ?? []).map((dept) => (
              <option key={dept.department_id} value={dept.department_id}>
                {dept.department_name} ({dept.department_id})
              </option>
            ))}
          </select>
          <select
            className="admin-select"
            value={roleFilter}
            onChange={(e) => { setRoleFilter(e.target.value); setPage(1); }}
            aria-label="Filter by role"
          >
            <option value="">All roles</option>
            <option value="OFFICER">Officer</option>
            <option value="SUPERVISOR">Supervisor</option>
            <option value="STAFF">All Staff</option>
            <option value="CITIZEN">Eligible Citizens</option>
            <option value="ADMIN">Administrators</option>
          </select>
          <select
            className="admin-select"
            value={activeFilter}
            onChange={(e) => { setActiveFilter(e.target.value); setPage(1); }}
            aria-label="Filter by status"
          >
            <option value="">All statuses</option>
            <option value="true">Active only</option>
            <option value="false">Inactive only</option>
          </select>
        </div>

        {staffQuery.isLoading ? (
          <div className="admin-loading">Loading accounts and memberships...</div>
        ) : staffQuery.isError ? (
          <div className="admin-empty">{extractAdminApiError(staffQuery.error).message}</div>
        ) : staffItems.length === 0 ? (
          <div className="admin-empty">No matching accounts found.</div>
        ) : (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Account</th>
                    <th>Platform Role</th>
                    <th>Department Memberships</th>
                    <th>Status</th>
                    <th>Assigned</th>
                    <th>Pending</th>
                    <th>Resolved</th>
                    <th>Overdue</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {staffItems.map((person) => (
                    <tr key={person.user_id}>
                      <td>
                        <strong>{person.display_name || "Unnamed account"}</strong>
                        <span className="admin-subtext admin-mono">{person.user_id.slice(0, 13)}...</span>
                      </td>
                      <td>
                        <span className={`admin-badge ${person.platform_role === "ADMIN" ? "purple" : person.platform_role === "STAFF" ? "blue" : "slate"}`}>
                          {person.platform_role}
                        </span>
                      </td>
                      <td>
                        {person.memberships.length === 0 ? (
                          <span className="admin-subtext">None</span>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                            {person.memberships.map((m) => (
                              <span key={m.membership_id} style={{ fontSize: 11.5 }}>
                                <strong>{m.department_id}</strong> &bull;{" "}
                                <span className={`admin-badge ${m.department_role === "SUPERVISOR" ? "purple" : "teal"}`}>
                                  {m.department_role}
                                </span>
                                {!m.is_active && <span className="admin-badge red" style={{ marginLeft: 4 }}>Inactive</span>}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td>
                        <span className={`admin-badge ${person.is_active ? "green" : "red"}`}>
                          {person.is_active ? "Active" : "Inactive"}
                        </span>
                      </td>
                      <td>{person.assigned_grievances}</td>
                      <td>{person.pending_grievances}</td>
                      <td>{person.resolved_grievances}</td>
                      <td style={{ color: person.overdue_grievances > 0 ? "#b42318" : undefined, fontWeight: 700 }}>
                        {person.overdue_grievances}
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="admin-btn compact"
                            onClick={() => setSelectedStaff(person)}
                          >
                            Manage
                          </button>
                          {person.platform_role !== "ADMIN" && person.is_active && (
                            <button
                              type="button"
                              className="admin-btn compact teal"
                              onClick={() => openAssignModal(person.user_id)}
                            >
                              + Role
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="admin-pagination">
              <span>
                Page {staffQuery.data?.page} of {staffQuery.data?.total_pages} ({staffQuery.data?.total_items} accounts)
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="admin-btn compact"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="admin-btn compact"
                  disabled={page >= (staffQuery.data?.total_pages ?? 1)}
                  onClick={() => setPage((p) => p + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
      </section>

      {/* Staff Detail Drawer/Modal */}
      {selectedStaff && (
        <div className="admin-modal-backdrop" role="dialog" aria-modal="true" aria-label="Manage staff profile">
          <div className="admin-modal">
            <div className="admin-modal-header">
              <h3>{selectedStaff.display_name || "Account Details"}</h3>
              <button type="button" className="admin-btn compact" onClick={() => setSelectedStaff(null)}>
                <X size={14} /> Close
              </button>
            </div>
            <div className="admin-modal-body">
              <div className="admin-detail-grid">
                <div className="admin-detail-item">
                  <span>Account UUID</span>
                  <strong className="admin-mono">{selectedStaff.user_id}</strong>
                </div>
                <div className="admin-detail-item">
                  <span>Platform Role &amp; Status</span>
                  <strong>{selectedStaff.platform_role} &bull; {selectedStaff.is_active ? "Active" : "Inactive"}</strong>
                </div>
                <div className="admin-detail-item">
                  <span>Assigned / Pending / Overdue</span>
                  <strong>{selectedStaff.assigned_grievances} / {selectedStaff.pending_grievances} / {selectedStaff.overdue_grievances}</strong>
                </div>
                <div className="admin-detail-item">
                  <span>Updated</span>
                  <strong>{formatAdminDateTime(selectedStaff.updated_at)}</strong>
                </div>
              </div>

              <div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                  <strong style={{ fontSize: 13 }}>Department Memberships</strong>
                  {selectedStaff.platform_role !== "ADMIN" && selectedStaff.is_active && (
                    <button
                      type="button"
                      className="admin-btn compact teal"
                      onClick={() => openAssignModal(selectedStaff.user_id)}
                    >
                      <Plus size={13} /> Add Department Role
                    </button>
                  )}
                </div>
                {selectedStaff.memberships.length === 0 ? (
                  <p className="admin-subtext">No department memberships assigned.</p>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    {selectedStaff.memberships.map((m) => (
                      <div
                        key={m.membership_id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: 10,
                          padding: "10px 12px",
                          border: "1px solid #e2e8f0",
                          borderRadius: 8,
                          background: "#f8fafc",
                        }}
                      >
                        <div>
                          <strong style={{ fontSize: 12.5 }}>{m.department_name || m.department_id}</strong>
                          <div className="admin-subtext">
                            {m.department_id} &bull; {m.department_role} &bull; {m.is_active ? "Active" : "Inactive"} &bull; {m.active_assigned_count} active cases
                          </div>
                        </div>
                        <button
                          type="button"
                          className="admin-btn compact"
                          onClick={() => openEditMembership(selectedStaff, m)}
                        >
                          <Edit3 size={13} /> Edit
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div className="admin-modal-footer">
              <button
                type="button"
                className={`admin-btn ${selectedStaff.is_active ? "danger" : "teal"}`}
                onClick={() => {
                  setStatusTarget(selectedStaff);
                  setStatusReason("");
                }}
              >
                {selectedStaff.is_active ? <UserX size={14} /> : <UserCheck size={14} />}
                {selectedStaff.is_active ? "Deactivate Account" : "Reactivate Account"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Assign Role Modal */}
      {assignModalOpen && (
        <div className="admin-modal-backdrop" role="dialog" aria-modal="true" aria-label="Assign staff role">
          <div className="admin-modal">
            <div className="admin-modal-header">
              <h3>Assign Officer / Supervisor Role</h3>
              <button type="button" className="admin-btn compact" onClick={() => setAssignModalOpen(false)}>
                <X size={14} />
              </button>
            </div>
            <div className="admin-modal-body">
              <div className="admin-alert info">
                <span>
                  Assigning a department role preserves the account&apos;s identity and historical citizen records. Accounts with <strong>CITIZEN</strong> role are atomically promoted to <strong>STAFF</strong>. ADMIN creation is blocked.
                </span>
              </div>

              <div className="admin-field">
                <label htmlFor="assign-account-search">Search Eligible Accounts (Server-Side)</label>
                <input
                  id="assign-account-search"
                  type="search"
                  className="admin-input"
                  value={modalSearch}
                  onChange={(e) => {
                    setModalSearch(e.target.value);
                    setModalPage(1);
                  }}
                  placeholder="Search by display name, account ID, or department..."
                />
                {selectedTargetAccount && (
                  <div style={{ fontSize: 12, marginTop: 6, color: "#0f766e", fontWeight: 600 }}>
                    Selected: {selectedTargetAccount.display_name || "Unnamed Account"} ({selectedTargetAccount.platform_role})
                  </div>
                )}
                {eligibleAccountsQuery.isLoading ? (
                  <div className="admin-loading" style={{ padding: "8px 0" }}>Searching accounts...</div>
                ) : eligibleAccountsQuery.isError ? (
                  <div className="admin-empty" style={{ padding: "8px 0" }}>
                    {extractAdminApiError(eligibleAccountsQuery.error).message}
                  </div>
                ) : eligibleAccounts.length === 0 ? (
                  <div className="admin-empty" style={{ padding: "8px 0" }}>
                    No eligible active accounts matched this search on page {modalPage}.
                  </div>
                ) : (
                  <div style={{ maxHeight: 160, overflowY: "auto", border: "1px solid #e2e8f0", borderRadius: 8, marginTop: 6 }}>
                    {eligibleAccounts.map((u) => {
                      const isSelected = u.user_id === assignUserId;
                      return (
                        <button
                          key={u.user_id}
                          type="button"
                          onClick={() => {
                            setAssignUserId(u.user_id);
                            setSelectedTargetAccount(u);
                            setAssignConfirmStep(false);
                          }}
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            width: "100%",
                            padding: "8px 10px",
                            border: "none",
                            borderBottom: "1px solid #f1f5f9",
                            background: isSelected ? "#f0fdfa" : "#ffffff",
                            cursor: "pointer",
                            textAlign: "left",
                            fontSize: 13,
                          }}
                        >
                          <span>
                            <strong>{u.display_name || "Unnamed Account"}</strong>
                            <span style={{ color: "#64748b", marginLeft: 8, fontSize: 12 }}>
                              {u.platform_role}
                            </span>
                          </span>
                          <span className="admin-mono" style={{ fontSize: 11, color: "#64748b" }}>
                            {isSelected ? "Selected" : u.user_id.slice(0, 8)}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
                {eligibleAccountsQuery.data && eligibleAccountsQuery.data.total_pages > 1 && (
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 6, fontSize: 12 }}>
                    <span>
                      Page {eligibleAccountsQuery.data.page} of {eligibleAccountsQuery.data.total_pages} ({eligibleAccountsQuery.data.total_items} active)
                    </span>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="admin-btn compact"
                        disabled={modalPage <= 1}
                        onClick={() => setModalPage((p) => p - 1)}
                      >
                        Previous
                      </button>
                      <button
                        type="button"
                        className="admin-btn compact"
                        disabled={modalPage >= eligibleAccountsQuery.data.total_pages}
                        onClick={() => setModalPage((p) => p + 1)}
                      >
                        Next
                      </button>
                    </div>
                  </div>
                )}
              </div>

              <div className="admin-field">
                <label htmlFor="assign-dept">Department</label>
                <select
                  id="assign-dept"
                  className="admin-select"
                  value={assignDeptId}
                  onChange={(e) => { setAssignDeptId(e.target.value); setAssignConfirmStep(false); }}
                >
                  <option value="">Select department...</option>
                  {(departmentsQuery.data ?? []).map((dept) => (
                    <option key={dept.department_id} value={dept.department_id}>
                      {dept.department_name} ({dept.department_id})
                    </option>
                  ))}
                </select>
              </div>

              <div className="admin-field">
                <label htmlFor="assign-role">Department Role</label>
                <select
                  id="assign-role"
                  className="admin-select"
                  value={assignRole}
                  onChange={(e) => { setAssignRole(e.target.value as DepartmentRole); setAssignConfirmStep(false); }}
                >
                  <option value="OFFICER">OFFICER (handles assigned grievances)</option>
                  <option value="SUPERVISOR">SUPERVISOR (monitors &amp; assigns department queue)</option>
                </select>
              </div>

              <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={assignActive}
                  onChange={(e) => setAssignActive(e.target.checked)}
                />
                Membership active immediately
              </label>

              <div className="admin-field">
                <label htmlFor="assign-reason">Administrative Reason (required, min 5 chars)</label>
                <textarea
                  id="assign-reason"
                  className="admin-textarea"
                  value={assignReason}
                  onChange={(e) => { setAssignReason(e.target.value); setAssignConfirmStep(false); }}
                  placeholder="e.g., Appointed as Water Supply nodal officer for Nanded district"
                />
              </div>

              {assignConfirmStep && (
                <div className="admin-alert warning">
                  <span>
                    <strong>Confirm Role Change:</strong> Grant{" "}
                    <strong>{assignRole}</strong> in <strong>{assignDeptId}</strong> to{" "}
                    <strong>{selectedTargetAccount?.display_name || assignUserId.slice(0, 8)}</strong>
                    {selectedTargetAccount?.platform_role === "CITIZEN" ? " (promotes platform role CITIZEN → STAFF)" : ""}.
                    This action is permanently recorded in the audit log.
                  </span>
                </div>
              )}
            </div>
            <div className="admin-modal-footer">
              <button type="button" className="admin-btn" onClick={() => setAssignModalOpen(false)}>
                Cancel
              </button>
              {!assignConfirmStep ? (
                <button
                  type="button"
                  className="admin-btn primary"
                  disabled={!assignUserId || !assignDeptId || assignReason.trim().length < 5}
                  onClick={() => setAssignConfirmStep(true)}
                >
                  Review &amp; Confirm
                </button>
              ) : (
                <button
                  type="button"
                  className="admin-btn teal"
                  disabled={createMembershipMutation.isPending}
                  onClick={() => createMembershipMutation.mutate()}
                >
                  <ShieldCheck size={14} />
                  {createMembershipMutation.isPending ? "Saving..." : "Confirm & Assign Role"}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Edit Membership Modal */}
      {editMemTarget && (
        <div className="admin-modal-backdrop" role="dialog" aria-modal="true" aria-label="Edit department membership">
          <div className="admin-modal">
            <div className="admin-modal-header">
              <h3>Edit / Transfer Membership</h3>
              <button type="button" className="admin-btn compact" onClick={() => setEditMemTarget(null)}>
                <X size={14} />
              </button>
            </div>
            <div className="admin-modal-body">
              <div className="admin-field">
                <label>Department</label>
                <select className="admin-select" value={editDeptId} onChange={(e) => setEditDeptId(e.target.value)}>
                  {(departmentsQuery.data ?? []).map((dept) => (
                    <option key={dept.department_id} value={dept.department_id}>
                      {dept.department_name} ({dept.department_id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="admin-field">
                <label>Department Role</label>
                <select className="admin-select" value={editRole} onChange={(e) => setEditRole(e.target.value as DepartmentRole)}>
                  <option value="OFFICER">OFFICER</option>
                  <option value="SUPERVISOR">SUPERVISOR</option>
                </select>
              </div>
              <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                <input type="checkbox" checked={editActive} onChange={(e) => setEditActive(e.target.checked)} />
                Membership active
              </label>
              <div className="admin-field">
                <label>Reason (required)</label>
                <textarea
                  className="admin-textarea"
                  value={editReason}
                  onChange={(e) => setEditReason(e.target.value)}
                  placeholder="Describe why this membership is being updated or transferred"
                />
              </div>
            </div>
            <div className="admin-modal-footer">
              <button type="button" className="admin-btn" onClick={() => setEditMemTarget(null)}>Cancel</button>
              <button
                type="button"
                className="admin-btn teal"
                disabled={editReason.trim().length < 5 || updateMembershipMutation.isPending}
                onClick={() => updateMembershipMutation.mutate()}
              >
                {updateMembershipMutation.isPending ? "Saving..." : "Save Membership Change"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Account Status Modal */}
      {statusTarget && (
        <div className="admin-modal-backdrop" role="dialog" aria-modal="true" aria-label="Change account status">
          <div className="admin-modal">
            <div className="admin-modal-header">
              <h3>{statusTarget.is_active ? "Deactivate Account" : "Reactivate Account"}</h3>
              <button type="button" className="admin-btn compact" onClick={() => setStatusTarget(null)}>
                <X size={14} />
              </button>
            </div>
            <div className="admin-modal-body">
              <div className={`admin-alert ${statusTarget.is_active ? "warning" : "info"}`}>
                <span>
                  {statusTarget.is_active
                    ? "Deactivation atomically disables any active department memberships for this user, and is blocked if this account has open assigned grievances, incomplete E03 departmental tasks, or is the last active administrator."
                    : "Reactivating restores account sign-in only; previously deactivated department memberships are NOT silently restored and must be re-assigned explicitly."}
                </span>
              </div>
              <div className="admin-field">
                <label>Administrative Reason (required)</label>
                <textarea
                  className="admin-textarea"
                  value={statusReason}
                  onChange={(e) => setStatusReason(e.target.value)}
                  placeholder="Provide official reason for changing account status"
                />
              </div>
            </div>
            <div className="admin-modal-footer">
              <button type="button" className="admin-btn" onClick={() => setStatusTarget(null)}>Cancel</button>
              <button
                type="button"
                className={`admin-btn ${statusTarget.is_active ? "danger" : "teal"}`}
                disabled={statusReason.trim().length < 5 || updateStatusMutation.isPending}
                onClick={() => updateStatusMutation.mutate()}
              >
                {updateStatusMutation.isPending
                  ? "Saving..."
                  : statusTarget.is_active
                    ? "Confirm Deactivation"
                    : "Confirm Reactivation"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

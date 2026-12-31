import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Search, RefreshCw, X, Eye, Clock3, AlertCircle,
  CheckCircle2, FileText, ShieldAlert, Play, CalendarDays
} from "lucide-react";

import {
  staffApi,
  type StaffGrievanceQueueItem,
  type StaffGrievanceDetail,
  type GrievanceStatus,
  type GrievancePriority
} from "../../api/staff";

import SearchableSelect from "../../components/officer/SearchableSelect";
import "./assigned-to-me.css";

const PAGE_SIZE = 20;

const statuses: { value: string; label: string }[] = [
  { value: "SUBMITTED", label: "Submitted" },
  { value: "ASSIGNED", label: "Assigned" },
  { value: "IN_PROGRESS", label: "In progress" },
  { value: "RESOLVED", label: "Resolved" },
  { value: "CLOSED", label: "Closed" },
  { value: "REOPENED", label: "Reopened" }
];

const priorities: { value: string; label: string }[] = [
  { value: "CRITICAL", label: "Critical" },
  { value: "HIGH", label: "High" },
  { value: "MEDIUM", label: "Medium" },
  { value: "LOW", label: "Low" }
];

function dateLabel(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";

  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric"
  }).format(date);
}

function slaLabel(item: StaffGrievanceQueueItem) {
  if (item.is_overdue || item.remaining_seconds <= 0) return "Overdue";

  const days = Math.floor(item.remaining_seconds / 86400);
  const hours = Math.floor((item.remaining_seconds % 86400) / 3600);

  if (days > 0) return `${days}d ${hours}h left`;
  if (hours > 0) return `${hours}h left`;

  return `${Math.max(1, Math.floor(item.remaining_seconds / 60))}m left`;
}

function StatusBadge({ status }: { status: GrievanceStatus }) {
  return (
    <span className={`am-status am-status-${status.toLowerCase()}`}>
      <span />
      {status.replaceAll("_", " ")}
    </span>
  );
}

function PriorityBadge({ priority }: { priority: GrievancePriority }) {
  return (
    <span className={`am-priority am-priority-${priority.toLowerCase()}`}>
      {priority}
    </span>
  );
}

function DetailModal({
  detail,
  loading,
  actionLoading,
  actionError,
  onClose,
  onStartWork
}: {
  detail: StaffGrievanceDetail | null;
  loading: boolean;
  actionLoading: boolean;
  actionError: string;
  onClose: () => void;
  onStartWork: () => void;
}) {
  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !actionLoading) onClose();
    };

    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [onClose, actionLoading]);

  const canStart = detail?.allowed_actions.includes("START_WORK") ?? false;

  return (
    <div
      className="am-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !actionLoading) onClose();
      }}
    >
      <section className="am-modal" role="dialog" aria-modal="true" aria-labelledby="am-modal-title">
        <header className="am-modal-header">
          <div>
            <span className="am-eyebrow">ASSIGNED GRIEVANCE</span>
            <h2 id="am-modal-title">Grievance details</h2>
          </div>
          <button type="button" className="am-icon-button" onClick={onClose} disabled={actionLoading} aria-label="Close">
            <X size={19} />
          </button>
        </header>

        {loading ? (
          <div className="am-modal-state">
            <span className="am-spinner" />
            Loading grievance details...
          </div>
        ) : !detail ? (
          <div className="am-modal-state am-error-text">
            <AlertCircle size={19} />
            Unable to load grievance details.
          </div>
        ) : (
          <>
            <div className="am-reference-row">
              <div>
                <span>REFERENCE ID</span>
                <strong>{detail.tracking_number}</strong>
              </div>
              <StatusBadge status={detail.status} />
            </div>

            <h3 className="am-detail-title">
              {detail.title || "Title unavailable"}
            </h3>

            <div className="am-detail-grid">
              <div><span>Category</span><strong>{detail.category}</strong></div>
              <div><span>Priority</span><PriorityBadge priority={detail.priority} /></div>
              <div><span>Department</span><strong>{detail.department_name}</strong></div>
              <div><span>Taluka</span><strong>{detail.taluka_name || "—"}</strong></div>
              <div><span>Submitted</span><strong>{dateLabel(detail.submitted_at)}</strong></div>
              <div><span>SLA deadline</span><strong className={detail.is_overdue ? "am-danger" : ""}>{dateLabel(detail.sla_due_at)}</strong></div>
              <div><span>Assigned on</span><strong>{dateLabel(detail.active_assignment?.assigned_at)}</strong></div>
              <div><span>Assigned by</span><strong>{detail.active_assignment?.assigned_by_display_name || "—"}</strong></div>
            </div>

            {detail.is_sensitive || detail.identity_hiding ? (
              <div className="am-privacy-notice">
                <ShieldAlert size={19} />
                <div>
                  <strong>Restricted grievance information</strong>
                  <p>Additional description and location information are hidden under the applicable privacy restrictions.</p>
                </div>
              </div>
            ) : (
              <>
                {detail.location_description && (
                  <section className="am-detail-section">
                    <h3>Location information</h3>
                    <p>{detail.location_description}</p>
                  </section>
                )}

                <section className="am-detail-section">
                  <h3>Grievance description</h3>
                  <p>{detail.content_redacted ? "The grievance description is redacted." : detail.description || "No description available."}</p>
                </section>
              </>
            )}

            {detail.workflow_restricted && (
              <div className="am-privacy-notice">
                <ShieldAlert size={19} />
                <div>
                  <strong>Workflow restricted</strong>
                  <p>{detail.workflow_restriction_reason || "Workflow actions are restricted."}</p>
                </div>
              </div>
            )}

            {actionError && (
              <div className="am-action-error">
                <AlertCircle size={16} />
                {actionError}
              </div>
            )}
          </>
        )}

        <footer className="am-modal-footer">
          <button type="button" className="am-secondary-button" onClick={onClose} disabled={actionLoading}>
            Close
          </button>

          {detail && canStart && (
            <button
              type="button"
              className="am-start-button"
              onClick={onStartWork}
              disabled={actionLoading}
            >
              {actionLoading ? <span className="am-button-spinner" /> : <Play size={14} />}
              {actionLoading ? "Starting..." : "Start work"}
            </button>
          )}
        </footer>
      </section>
    </div>
  );
}
export default function AssignedToMe() {
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [page, setPage] = useState(1);
  const [totalItems, setTotalItems] = useState(0);
  const [totalPages, setTotalPages] = useState(0);

  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [assignmentDate, setAssignmentDate] = useState("");
  const [search, setSearch] = useState("");

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<StaffGrievanceDetail | null>(null);
  const [detailLoading] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [actionError, setActionError] = useState("");

  const loadAssigned = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const response = await staffApi.getAssignedToMe({
        page,
        page_size: PAGE_SIZE,
        ...(status ? { status: status as GrievanceStatus } : {}),
        ...(priority ? { priority: priority as GrievancePriority } : {}),
        ...(categoryId ? { category_id: categoryId } : {})
      });

      setItems(response.data.items);
      setTotalItems(response.data.total_items);
      setTotalPages(response.data.total_pages);
    } catch {
      setError("Unable to load your assigned grievances. Please try again.");
      setItems([]);
      setTotalItems(0);
      setTotalPages(0);
    } finally {
      setLoading(false);
    }
  }, [page, status, priority, categoryId]);

  useEffect(() => {
    void Promise.resolve().then(loadAssigned);
  }, [loadAssigned]);

  const categories = useMemo(() => {
    const values = new Map<string, string>();
    items.forEach((item) => values.set(item.category_id, item.category));
    return [...values.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [items]);

  const filteredItems = useMemo(() => {
    const query = search.trim().toLowerCase();

    return items.filter((item) => {
      const matchesSearch = !query || [
        item.tracking_number,
        item.title || "",
        item.category,
        item.department_name,
        item.taluka_name
      ].some((value) => value.toLowerCase().includes(query));

      const assignedDate = item.active_assignment?.assigned_at
        ? new Date(item.active_assignment.assigned_at).toLocaleDateString("en-CA")
        : "";

      const matchesDate = !assignmentDate || assignedDate === assignmentDate;

      return matchesSearch && matchesDate;
    });
  }, [items, search, assignmentDate]);

  const counts = useMemo(() => ({
    inProgress: items.filter((item) => item.status === "IN_PROGRESS").length,
    pending: items.filter((item) => ["SUBMITTED", "ASSIGNED", "REOPENED"].includes(item.status)).length,
    overdue: items.filter((item) => item.is_overdue).length
  }), [items]);

  const navigate = useNavigate();

  const openDetails = useCallback((id: string) => {
    navigate(`/officer/grievances/${id}`);
  }, [navigate]);

  const closeDetails = useCallback(() => {
    if (actionLoading) return;
    setSelectedId(null);
    setDetail(null);
    setActionError("");
  }, [actionLoading]);

  const startWork = useCallback(async () => {
    if (!detail || !detail.allowed_actions.includes("START_WORK")) return;

    const confirmed = window.confirm(
      `Start work on grievance ${detail.tracking_number}? This will update its official workflow status.`
    );

    if (!confirmed) return;

    setActionLoading(true);
    setActionError("");

    try {
      await staffApi.startWork(
        detail.grievance_id,
        { expected_version: detail.version },
        crypto.randomUUID()
      );

      const refreshed = await staffApi.getStaffGrievance(detail.grievance_id);
      setDetail(refreshed.data);
      await loadAssigned();
    } catch (error: unknown) {
      const statusCode = (
        error as { response?: { status?: number } }
      )?.response?.status;

      if (statusCode === 409) {
        setActionError("This grievance was updated by another user. Details have been refreshed.");
        try {
          const refreshed = await staffApi.getStaffGrievance(detail.grievance_id);
          setDetail(refreshed.data);
          await loadAssigned();
        } catch {
          setActionError("Version conflict detected. Please close and reopen this grievance.");
        }
      } else {
        setActionError("Unable to start work. Please refresh the grievance and try again.");
      }
    } finally {
      setActionLoading(false);
    }
  }, [detail, loadAssigned]);

  function clearFilters() {
    setStatus("");
    setPriority("");
    setCategoryId("");
    setAssignmentDate("");
    setSearch("");
    setPage(1);
  }

  const hasFilters = Boolean(status || priority || categoryId || assignmentDate || search);

  const first = totalItems === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const last = Math.min(page * PAGE_SIZE, totalItems);

  return (
    <div className="assigned-page">
      <div className="am-page-header">
        <div>
          <span className="am-eyebrow">OFFICER WORKSPACE</span>
          <h1>Assigned to Me</h1>
          <p>Review and work on grievances currently assigned to your account.</p>
        </div>

        <button type="button" className="am-refresh" onClick={() => void loadAssigned()} disabled={loading}>
          <RefreshCw size={14} className={loading ? "am-spin" : ""} />
          Refresh
        </button>
      </div>

      <section className="am-summary-grid">
        <article className="am-summary-card">
          <span className="am-summary-icon"><FileText size={18} /></span>
          <div><strong>{totalItems.toLocaleString("en-IN")}</strong><span>Total assigned</span></div>
        </article>
        <article className="am-summary-card">
          <span className="am-summary-icon am-teal"><Play size={17} /></span>
          <div><strong>{counts.inProgress}</strong><span>In progress · current page</span></div>
        </article>
        <article className="am-summary-card">
          <span className="am-summary-icon am-amber"><Clock3 size={18} /></span>
          <div><strong>{counts.pending}</strong><span>Pending · current page</span></div>
        </article>
        <article className="am-summary-card">
          <span className="am-summary-icon am-red"><AlertCircle size={18} /></span>
          <div><strong>{counts.overdue}</strong><span>Overdue · current page</span></div>
        </article>
      </section>

      <section className="am-workspace">
        <header className="am-workspace-heading">
          <div>
            <h2>Your assigned grievances</h2>
            <p>Records currently assigned to your officer account.</p>
          </div>
          <span>{totalItems.toLocaleString("en-IN")} records</span>
        </header>

        <div className="am-filters">
          <label className="am-search">
            <Search size={16} />
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search reference, title or department"
              aria-label="Search assigned grievances"
            />
            {search && <button type="button" onClick={() => setSearch("")} aria-label="Clear search"><X size={14} /></button>}
          </label>

          <div className="am-filter-row">
            <SearchableSelect
              label="Status"
              placeholder="All statuses"
              value={status}
              options={statuses}
              onChange={(value: string) => { setStatus(value); setPage(1); }}
            />
            <SearchableSelect
              label="Priority"
              placeholder="All priorities"
              value={priority}
              options={priorities}
              onChange={(value: string) => { setPriority(value); setPage(1); }}
            />
            <SearchableSelect
              label="Category"
              placeholder="All categories"
              value={categoryId}
              options={categories.map(([value, label]) => ({ value, label }))}
              onChange={(value: string) => { setCategoryId(value); setPage(1); }}
            />

            <label className="am-date-filter">
              <span>Assignment date</span>
              <div><CalendarDays size={14} /><input type="date" value={assignmentDate} onChange={(event) => setAssignmentDate(event.target.value)} /></div>
            </label>

            {hasFilters && <button type="button" className="am-clear" onClick={clearFilters}>Clear filters</button>}
          </div>
        </div>

        {error && (
          <div className="am-error-banner">
            <AlertCircle size={17} />
            <span>{error}</span>
            <button type="button" onClick={() => void loadAssigned()}>Retry</button>
          </div>
        )}

        <div className="am-table-wrap">
          <table className="am-table">
            <thead>
              <tr>
                <th>Reference ID</th>
                <th>Complaint title</th>
                <th>Category</th>
                <th>Taluka</th>
                <th>Assigned date</th>
                <th>Priority</th>
                <th>Current status</th>
                <th>SLA deadline</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td colSpan={9}><div className="am-table-state"><span className="am-spinner" />Loading assigned grievances...</div></td></tr>
              ) : error ? (
                <tr><td colSpan={9}><div className="am-table-state">Assigned records could not be loaded.</div></td></tr>
              ) : filteredItems.length === 0 ? (
                <tr>
                  <td colSpan={9}>
                    <div className="am-empty">
                      <span><CheckCircle2 size={22} /></span>
                      <strong>{items.length === 0 ? "No grievances assigned to you" : "No matching grievances"}</strong>
                      <p>{items.length === 0 ? "Your assigned workload will appear here when grievances are assigned to your account." : "Try adjusting your search or filters."}</p>
                      {hasFilters && <button type="button" className="am-secondary" onClick={clearFilters}>Clear filters</button>}
                    </div>
                  </td>
                </tr>
              ) : filteredItems.map((item) => (
                <tr key={item.grievance_id}>
                  <td><span className="am-reference">{item.tracking_number}</span></td>
                  <td>
                    <div className="am-title">{item.title || "Title unavailable"}</div>
                    {item.content_redacted && <span className="am-redacted">Restricted content</span>}
                  </td>
                  <td>{item.category}</td>
                  <td>{item.taluka_name || "—"}</td>
                  <td>{dateLabel(item.active_assignment?.assigned_at)}</td>
                  <td><PriorityBadge priority={item.priority} /></td>
                  <td><StatusBadge status={item.status} /></td>
                  <td><span className={`am-sla ${item.is_overdue ? "am-danger" : ""}`}>{item.status === "RESOLVED" || item.status === "CLOSED" ? "Completed" : slaLabel(item)}</span></td>
                  <td>
                    <button type="button" className="am-view" onClick={() => void openDetails(item.grievance_id)}>
                      <Eye size={14} /> View details
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <footer className="am-pagination">
          <span>Showing <strong>{first}–{last}</strong> of <strong>{totalItems}</strong> assigned grievances</span>
          <div>
            <button type="button" disabled={page <= 1 || loading} onClick={() => setPage((value) => Math.max(1, value - 1))}>Previous</button>
            <span>Page {page} of {Math.max(1, totalPages)}</span>
            <button type="button" disabled={page >= totalPages || loading || totalPages === 0} onClick={() => setPage((value) => Math.min(totalPages, value + 1))}>Next</button>
          </div>
        </footer>
      </section>

      {selectedId && (
        <DetailModal
          detail={detail}
          loading={detailLoading}
          actionLoading={actionLoading}
          actionError={actionError}
          onClose={closeDetails}
          onStartWork={() => void startWork()}
        />
      )}
    </div>
  );
}





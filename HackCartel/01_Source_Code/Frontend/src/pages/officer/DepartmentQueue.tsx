import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Search,
  RefreshCw,
  Filter,
  ChevronLeft,
  ChevronRight,
  X,
  Eye,
  ShieldAlert,
  Clock3,
  AlertCircle,
  CheckCircle2,
  FileText,
  MapPin,
} from "lucide-react";

import {
  staffApi,
  type GrievanceStatus,
  type GrievancePriority,
  type StaffGrievanceQueueItem,
  type StaffGrievanceDetail,
} from "../../api/staff";

import SearchableSelect from "../../components/officer/SearchableSelect";
import "./department-queue.css";

const PAGE_SIZE = 20;

const STATUS_OPTIONS: { value: GrievanceStatus; label: string }[] = [
  { value: "SUBMITTED", label: "Submitted" },
  { value: "ASSIGNED", label: "Assigned" },
  { value: "IN_PROGRESS", label: "In progress" },
  { value: "RESOLVED", label: "Resolved" },
  { value: "CLOSED", label: "Closed" },
  { value: "REOPENED", label: "Reopened" },
];

const PRIORITY_OPTIONS: { value: GrievancePriority; label: string }[] = [
  { value: "CRITICAL", label: "Critical" },
  { value: "HIGH", label: "High" },
  { value: "MEDIUM", label: "Medium" },
  { value: "LOW", label: "Low" },
];

function formatDate(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";

  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(date);
}

function formatStatus(status: string) {
  return status.replaceAll("_", " ");
}

function formatRemaining(seconds: number) {
  if (seconds <= 0) return "Overdue";

  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);

  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h remaining`;

  return `${Math.max(1, Math.floor(seconds / 60))}m remaining`;
}

function StatusBadge({ status }: { status: GrievanceStatus }) {
  return (
    <span className={`dq-status dq-status-${status.toLowerCase()}`}>
      <span className="dq-status-dot" />
      {formatStatus(status)}
    </span>
  );
}

function PriorityBadge({ priority }: { priority: GrievancePriority }) {
  return (
    <span className={`dq-priority dq-priority-${priority.toLowerCase()}`}>
      {priority}
    </span>
  );
}

function DetailModal({
  detail,
  loading,
  onClose,
}: {
  detail: StaffGrievanceDetail | null;
  loading: boolean;
  onClose: () => void;
}) {
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div
      className="dq-modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="dq-detail-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="dq-detail-heading"
      >
        <header className="dq-modal-header">
          <div>
            <span className="dq-modal-eyebrow">GRIEVANCE RECORD</span>
            <h2 id="dq-detail-heading">Grievance details</h2>
          </div>
          <button
            type="button"
            className="dq-icon-button"
            onClick={onClose}
            aria-label="Close details"
          >
            <X size={19} />
          </button>
        </header>

        {loading ? (
          <div className="dq-modal-loading">
            <span className="dq-spinner" />
            Loading grievance details...
          </div>
        ) : !detail ? (
          <div className="dq-modal-error">
            <AlertCircle size={20} />
            Unable to load this grievance. Please close and try again.
          </div>
        ) : (
          <>
            <div className="dq-detail-reference">
              <div>
                <span>REFERENCE NUMBER</span>
                <strong>{detail.tracking_number}</strong>
              </div>
              <StatusBadge status={detail.status} />
            </div>

            <h3 className="dq-detail-title">
              {detail.title || "Grievance title unavailable"}
            </h3>

            <div className="dq-detail-grid">
              <div className="dq-detail-field">
                <span>Category</span>
                <strong>{detail.category}</strong>
              </div>

              <div className="dq-detail-field">
                <span>Priority</span>
                <PriorityBadge priority={detail.priority} />
              </div>

              <div className="dq-detail-field">
                <span>Department</span>
                <strong>{detail.department_name}</strong>
              </div>

              <div className="dq-detail-field">
                <span>Taluka</span>
                <strong>{detail.taluka_name}</strong>
              </div>

              <div className="dq-detail-field">
                <span>Submitted</span>
                <strong>{formatDate(detail.submitted_at)}</strong>
              </div>

              <div className="dq-detail-field">
                <span>SLA due</span>
                <strong className={detail.is_overdue ? "dq-danger-text" : ""}>
                  {formatDate(detail.sla_due_at)}
                </strong>
              </div>
            </div>

            {detail.is_sensitive || detail.identity_hiding ? (
              <div className="dq-privacy-notice">
                <ShieldAlert size={20} />
                <div>
                  <strong>Restricted grievance information</strong>
                  <p>
                    Description and location information are hidden under the
                    applicable privacy restrictions.
                  </p>
                </div>
              </div>
            ) : (
              <>
                {detail.location_description && (
                  <div className="dq-detail-section">
                    <h3>
                      <MapPin size={15} /> Location information
                    </h3>
                    <p>{detail.location_description}</p>
                  </div>
                )}

                <div className="dq-detail-section">
                  <h3>
                    <FileText size={15} /> Description
                  </h3>
                  <p>
                    {detail.content_redacted
                      ? "The grievance description is redacted."
                      : detail.description || "No description available."}
                  </p>
                </div>
              </>
            )}

            {detail.workflow_restricted && (
              <div className="dq-privacy-notice dq-workflow-notice">
                <ShieldAlert size={19} />
                <div>
                  <strong>Workflow restricted</strong>
                  <p>
                    {detail.workflow_restriction_reason ||
                      "Workflow actions are restricted for this grievance."}
                  </p>
                </div>
              </div>
            )}
          </>
        )}

        <footer className="dq-modal-footer">
          <button type="button" className="dq-secondary-button" onClick={onClose}>
            Close
          </button>
        </footer>
      </section>
    </div>
  );
}

export default function DepartmentQueue() {
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [page, setPage] = useState(1);
  const [totalItems, setTotalItems] = useState(0);
  const [totalPages, setTotalPages] = useState(0);

  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [overdue, setOverdue] = useState(false);
  const [search, setSearch] = useState("");

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] =
    useState<StaffGrievanceDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const response = await staffApi.getStaffQueue({
        page,
        page_size: PAGE_SIZE,
        ...(status ? { status: status as GrievanceStatus } : {}),
        ...(priority ? { priority: priority as GrievancePriority } : {}),
        ...(categoryId ? { category_id: categoryId } : {}),
        ...(overdue ? { overdue: true } : {}),
      });

      setItems(response.data.items);
      setTotalItems(response.data.total_items);
      setTotalPages(response.data.total_pages);
    } catch {
      setError("Unable to load department grievances. Please try again.");
      setItems([]);
      setTotalItems(0);
      setTotalPages(0);
    } finally {
      setLoading(false);
    }
  }, [page, status, priority, categoryId, overdue]);

  useEffect(() => {
    void Promise.resolve().then(loadQueue);
  }, [loadQueue]);

  const categories = useMemo(() => {
    const map = new Map<string, string>();

    items.forEach((item) => {
      map.set(item.category_id, item.category);
    });

    return [...map.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [items]);

  const filteredItems = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return items;

    return items.filter((item) =>
      [
        item.tracking_number,
        item.title || "",
        item.category,
        item.department_name,
        item.taluka_name,
      ].some((value) => value.toLowerCase().includes(query)),
    );
  }, [items, search]);

  function updateFilter(
    setter: (value: string) => void,
    value: string,
  ) {
    setter(value);
    setPage(1);
  }

  function clearFilters() {
    setStatus("");
    setPriority("");
    setCategoryId("");
    setOverdue(false);
    setSearch("");
    setPage(1);
  }

  const navigate = useNavigate();

  const openDetails = useCallback((id: string) => {
    navigate(`/officer/grievances/${id}`);
  }, [navigate]);

  const closeDetails = useCallback(() => {
    setSelectedId(null);
    setSelectedDetail(null);
    setDetailLoading(false);
  }, []);

  const hasFilters = Boolean(
    status || priority || categoryId || overdue || search,
  );

  const firstRecord = totalItems === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const lastRecord = Math.min(page * PAGE_SIZE, totalItems);

  return (
    <div className="department-queue">
      <div className="dq-page-header">
        <div>
          <div className="dq-eyebrow">OFFICER WORKSPACE</div>
          <h1>Department Queue</h1>
          <p>Review and manage grievances within your authorised department access.</p>
        </div>

        <button
          type="button"
          className="dq-refresh-button"
          onClick={() => void loadQueue()}
          disabled={loading}
        >
          <RefreshCw size={14} className={loading ? "dq-spinning" : ""} />
          Refresh
        </button>
      </div>

      <section className="dq-summary-row" aria-label="Queue summary">
        <div className="dq-summary-card">
          <span className="dq-summary-icon">
            <FileText size={17} />
          </span>
          <div>
            <strong>{totalItems.toLocaleString("en-IN")}</strong>
            <span>Department grievances</span>
          </div>
        </div>

        <div className="dq-summary-card">
          <span className="dq-summary-icon dq-summary-icon-teal">
            <CheckCircle2 size={17} />
          </span>
          <div>
            <strong>{filteredItems.length.toLocaleString("en-IN")}</strong>
            <span>Records on this page</span>
          </div>
        </div>

        <div className="dq-summary-card">
          <span className="dq-summary-icon dq-summary-icon-amber">
            <Clock3 size={17} />
          </span>
          <div>
            <strong>{items.filter((item) => item.is_overdue).length}</strong>
            <span>Overdue on this page</span>
          </div>
        </div>
      </section>

      <section className="dq-workspace">
        <div className="dq-queue-heading">
          <div>
            <h2>Grievance records</h2>
            <p>Department-wide records available under your access permissions.</p>
          </div>
          <span className="dq-total-label">
            {totalItems.toLocaleString("en-IN")} records
          </span>
        </div>

        <div className="dq-filter-panel">
          <div className="dq-search-box">
            <Search size={16} />
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search current page by reference or title"
              aria-label="Search current page"
            />
            {search && (
              <button
                type="button"
                onClick={() => setSearch("")}
                aria-label="Clear search"
              >
                <X size={15} />
              </button>
            )}
          </div>

          <div className="dq-filter-controls">
            <SearchableSelect
              label="Status"
              placeholder="All statuses"
              value={status}
              options={[
                ...STATUS_OPTIONS.map((option) => ({
                  value: option.value,
                  label: option.label,
                })),
              ]}
              onChange={(value) => updateFilter(setStatus, value)}
            />

            <SearchableSelect
              label="Priority"
              placeholder="All priorities"
              value={priority}
              options={PRIORITY_OPTIONS.map((option) => ({
                value: option.value,
                label: option.label,
              }))}
              onChange={(value) => updateFilter(setPriority, value)}
            />

            <SearchableSelect
              label="Category"
              placeholder="All categories"
              value={categoryId}
              options={categories.map(([id, name]) => ({
                value: id,
                label: name,
              }))}
              onChange={(value) => updateFilter(setCategoryId, value)}
            />

            <label className="dq-overdue-filter">
              <input
                type="checkbox"
                checked={overdue}
                onChange={(event) => {
                  setOverdue(event.target.checked);
                  setPage(1);
                }}
              />
              <span>Overdue only</span>
            </label>

            {hasFilters && (
              <button
                type="button"
                className="dq-clear-button"
                onClick={clearFilters}
              >
                Clear filters
              </button>
            )}
          </div>
        </div>

        {error && (
          <div className="dq-error">
            <AlertCircle size={17} />
            <span>{error}</span>
            <button type="button" onClick={() => void loadQueue()}>
              Retry
            </button>
          </div>
        )}

        <div className="dq-table-container">
          <table className="dq-table">
            <thead>
              <tr>
                <th>Reference ID</th>
                <th>Complaint</th>
                <th>Category</th>
                <th>Location</th>
                <th>Submitted</th>
                <th>Priority</th>
                <th>Current status</th>
                <th>SLA</th>
                <th>Action</th>
              </tr>
            </thead>

            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={9}>
                    <div className="dq-loading-state">
                      <span className="dq-spinner" />
                      Loading department records...
                    </div>
                  </td>
                </tr>
              ) : error ? (
                <tr>
                  <td colSpan={9}>
                    <div className="dq-inline-empty">
                      Department records could not be loaded.
                    </div>
                  </td>
                </tr>
              ) : filteredItems.length === 0 ? (
                <tr>
                  <td colSpan={9}>
                    <div className="dq-empty-state">
                      <div className="dq-empty-icon">
                        <Filter size={21} />
                      </div>
                      <strong>
                        {items.length === 0
                          ? "No department grievances"
                          : "No matching records"}
                      </strong>
                      <p>
                        {items.length === 0
                          ? "There are currently no grievances available in your authorised department queue."
                          : "Try changing your search or filters."}
                      </p>
                      {hasFilters && (
                        <button
                          type="button"
                          className="dq-secondary-button"
                          onClick={clearFilters}
                        >
                          Clear filters
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ) : (
                filteredItems.map((item) => (
                  <tr key={item.grievance_id}>
                    <td>
                      <span className="dq-reference">
                        {item.tracking_number}
                      </span>
                    </td>

                    <td>
                      <div className="dq-complaint-title">
                        {item.title || "Title unavailable"}
                      </div>
                      {item.content_redacted && (
                        <span className="dq-redacted-label">
                          Restricted content
                        </span>
                      )}
                    </td>

                    <td>
                      <span className="dq-category">{item.category}</span>
                    </td>

                    <td>
                      <span className="dq-location">
                        {item.taluka_name || "—"}
                      </span>
                    </td>

                    <td>
                      <span className="dq-date">
                        {formatDate(item.submitted_at)}
                      </span>
                    </td>

                    <td>
                      <PriorityBadge priority={item.priority} />
                    </td>

                    <td>
                      <StatusBadge status={item.status} />
                    </td>

                    <td>
                      <span
                        className={`dq-sla ${item.is_overdue ? "overdue" : ""}`}
                      >
                        {formatRemaining(item.remaining_seconds)}
                      </span>
                    </td>

                    <td>
                      <button
                        type="button"
                        className="dq-view-button"
                        onClick={() => void openDetails(item.grievance_id)}
                      >
                        <Eye size={14} />
                        View
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <footer className="dq-pagination">
          <span className="dq-pagination-info">
            Showing <strong>{firstRecord}–{lastRecord}</strong> of{" "}
            <strong>{totalItems}</strong> records
            {search && ` · ${filteredItems.length} match current-page search`}
          </span>

          <div className="dq-pagination-actions">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => setPage((current) => Math.max(1, current - 1))}
              aria-label="Previous page"
            >
              <ChevronLeft size={16} />
              Previous
            </button>

            <span className="dq-page-indicator">
              Page {page} of {Math.max(totalPages, 1)}
            </span>

            <button
              type="button"
              disabled={page >= totalPages || loading || totalPages === 0}
              onClick={() =>
                setPage((current) => Math.min(totalPages, current + 1))
              }
              aria-label="Next page"
            >
              Next
              <ChevronRight size={16} />
            </button>
          </div>
        </footer>
      </section>

      {selectedId && (
        <DetailModal
          detail={selectedDetail}
          loading={detailLoading}
          onClose={closeDetails}
        />
      )}
    </div>
  );
}





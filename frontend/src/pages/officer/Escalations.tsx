import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertCircle, AlertTriangle, Clock3, RefreshCw, Search,
  ShieldAlert, Eye, X, CheckCircle2
} from "lucide-react";
import { staffApi, type StaffGrievanceQueueItem, type StaffGrievanceDetail } from "../../api/staff";
import SearchableSelect from "../../components/officer/SearchableSelect";
import "./escalations.css";

const PAGE_SIZE = 50;
const DUE_SOON_SECONDS = 24 * 60 * 60;

const statusOptions = [
  { value: "SUBMITTED", label: "Submitted" },
  { value: "ASSIGNED", label: "Assigned" },
  { value: "IN_PROGRESS", label: "In progress" },
  { value: "RESOLVED", label: "Resolved" },
  { value: "CLOSED", label: "Closed" },
  { value: "REOPENED", label: "Reopened" },
];

const priorityOptions = [
  { value: "CRITICAL", label: "Critical" },
  { value: "HIGH", label: "High" },
  { value: "MEDIUM", label: "Medium" },
  { value: "LOW", label: "Low" },
];

function formatRemaining(seconds: number) {
  if (seconds <= 0) {
    const hours = Math.floor(Math.abs(seconds) / 3600);
    const days = Math.floor(hours / 24);
    return days > 0 ? `${days}d overdue` : `${Math.max(1, hours)}h overdue`;
  }

  const hours = Math.floor(seconds / 3600);
  const days = Math.floor(hours / 24);

  if (days > 0) return `${days}d ${hours % 24}h left`;
  if (hours > 0) return `${hours}h left`;
  return `${Math.max(1, Math.floor(seconds / 60))}m left`;
}

function formatDate(value: string) {
  return new Date(value).toLocaleDateString("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function EscalationDetail({
  detail,
  loading,
  onClose,
}: {
  detail: StaffGrievanceDetail | null;
  loading: boolean;
  onClose: () => void;
}) {
  return (
    <div className="es-modal-backdrop" onMouseDown={onClose}>
      <section
        className="es-detail-modal"
        role="dialog"
        aria-modal="true"
        aria-label="Grievance details"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header>
          <div>
            <span className="es-eyebrow">GRIEVANCE RECORD</span>
            <h2>Case details</h2>
          </div>
          <button type="button" onClick={onClose} aria-label="Close details">
            <X size={19} />
          </button>
        </header>

        {loading ? (
          <div className="es-modal-loading">
            <RefreshCw className="es-spin" size={20} />
            Loading grievance details...
          </div>
        ) : detail ? (
          <div className="es-detail-content">
            <div className="es-detail-reference">{detail.tracking_number}</div>
            <h3>{detail.title || "Untitled grievance"}</h3>
            <div className="es-detail-grid">
              <div><span>Category</span><strong>{detail.category}</strong></div>
              <div><span>Department</span><strong>{detail.department_name}</strong></div>
              <div><span>Taluka</span><strong>{detail.taluka_name}</strong></div>
              <div><span>Priority</span><strong>{detail.priority}</strong></div>
              <div><span>Status</span><strong>{detail.status.replaceAll("_", " ")}</strong></div>
              <div><span>Submitted</span><strong>{formatDate(detail.submitted_at)}</strong></div>
              <div><span>SLA deadline</span><strong>{formatDate(detail.sla_due_at)}</strong></div>
            </div>

            {detail.is_sensitive || detail.identity_hiding ? (
              <div className="es-privacy-note">
                <ShieldAlert size={17} />
                Sensitive grievance information is restricted.
              </div>
            ) : (
              detail.description && (
                <div className="es-description">
                  <span>Description</span>
                  <p>{detail.description}</p>
                </div>
              )
            )}

            {detail.workflow_restricted && (
              <div className="es-privacy-note">
                <ShieldAlert size={17} />
                {detail.workflow_restriction_reason || "Workflow actions are restricted."}
              </div>
            )}
          </div>
        ) : (
          <div className="es-modal-loading">
            <AlertCircle size={20} />
            Unable to load grievance details. Please close and retry.
          </div>
        )}

        <footer>
          <button type="button" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  );
}

export default function Escalations() {
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [category, setCategory] = useState("");
  const [attentionFilter, setAttentionFilter] = useState("ALL");
  const [selectedDetail, setSelectedDetail] = useState<StaffGrievanceDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const firstResponse = await staffApi.getStaffQueue({
        page: 1,
        page_size: PAGE_SIZE,
      });
      let allItems = [...firstResponse.data.items];
      const totalPages = Math.max(1, firstResponse.data.total_pages);

      if (totalPages > 1) {
        const remaining = await Promise.all(
          Array.from({ length: totalPages - 1 }, (_, index) =>
            staffApi.getStaffQueue({
              page: index + 2,
              page_size: PAGE_SIZE,
            }),
          ),
        );
        allItems = [
          ...allItems,
          ...remaining.flatMap((response) => response.data.items),
        ];
      }

      setItems(allItems);
      setTotalItems(firstResponse.data.total_items);
    } catch {
      setError("Unable to load grievance records. Please check your connection and retry.");
      setItems([]);
      setTotalItems(0);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void Promise.resolve().then(loadQueue);
  }, [loadQueue]);

  const categories = useMemo(
    () => [...new Map(items.map((item) => [item.category_id, item.category])).entries()]
      .map(([value, label]) => ({ value, label })),
    [items],
  );

  const attentionItems = useMemo(() => items.filter((item) => {
    const active = item.status !== "RESOLVED" && item.status !== "CLOSED";
    return active && (
      item.is_overdue ||
      item.remaining_seconds <= DUE_SOON_SECONDS ||
      item.priority === "CRITICAL"
    );
  }), [items]);

  const filteredItems = useMemo(() => {
    const query = search.trim().toLowerCase();

    return attentionItems.filter((item) => {
      const matchesSearch = !query ||
        item.tracking_number.toLowerCase().includes(query) ||
        (item.title || "").toLowerCase().includes(query) ||
        item.department_name.toLowerCase().includes(query);

      const matchesStatus = !status || item.status === status;
      const matchesPriority = !priority || item.priority === priority;
      const matchesCategory = !category || item.category_id === category;

      const matchesAttention =
        attentionFilter === "ALL" ||
        (attentionFilter === "OVERDUE" && item.is_overdue) ||
        (attentionFilter === "CRITICAL" && item.priority === "CRITICAL") ||
        (attentionFilter === "DUE_SOON" &&
          !item.is_overdue &&
          item.remaining_seconds <= DUE_SOON_SECONDS);

      return matchesSearch && matchesStatus && matchesPriority &&
        matchesCategory && matchesAttention;
    }).sort((a, b) => {
      if (a.is_overdue !== b.is_overdue) return a.is_overdue ? -1 : 1;
      return a.remaining_seconds - b.remaining_seconds;
    });
  }, [attentionItems, search, status, priority, category, attentionFilter]);

  const overdueCount = attentionItems.filter((item) => item.is_overdue).length;
  const criticalCount = attentionItems.filter((item) => item.priority === "CRITICAL").length;
  const dueSoonCount = attentionItems.filter(
    (item) => !item.is_overdue && item.remaining_seconds <= DUE_SOON_SECONDS,
  ).length;

  const navigate = useNavigate();

  function openDetails(id: string) {
    navigate(`/officer/grievances/${id}`);
  }

  const hasFilters = Boolean(search || status || priority || category || attentionFilter !== "ALL");

  function clearFilters() {
    setSearch("");
    setStatus("");
    setPriority("");
    setCategory("");
    setAttentionFilter("ALL");
  }

  return (
    <div className="es-page">
      <div className="es-page-header">
        <div>
          <span className="es-eyebrow">OFFICER WORKSPACE</span>
          <h1>Escalations</h1>
          <p>Monitor grievances requiring priority attention based on SLA and urgency.</p>
          <div className="es-live-label">
            <ShieldAlert size={14} /> SLA-based monitoring
            <span /> Records from grievance management system
          </div>
        </div>
        <button className="es-refresh" type="button" onClick={() => void loadQueue()} disabled={loading}>
          <RefreshCw size={14} className={loading ? "es-spin" : ""} />
          Refresh data
        </button>
      </div>

      <section className="es-summary-grid">
        <button className={`es-summary-card es-red ${attentionFilter === "OVERDUE" ? "selected" : ""}`}
          onClick={() => setAttentionFilter(attentionFilter === "OVERDUE" ? "ALL" : "OVERDUE")}>
          <span className="es-summary-icon"><AlertCircle size={19} /></span>
          <span className="es-summary-copy"><strong>{overdueCount}</strong><small>Overdue cases</small></span>
        </button>
        <button className={`es-summary-card es-orange ${attentionFilter === "CRITICAL" ? "selected" : ""}`}
          onClick={() => setAttentionFilter(attentionFilter === "CRITICAL" ? "ALL" : "CRITICAL")}>
          <span className="es-summary-icon"><AlertTriangle size={19} /></span>
          <span className="es-summary-copy"><strong>{criticalCount}</strong><small>Critical priority</small></span>
        </button>
        <button className={`es-summary-card es-amber ${attentionFilter === "DUE_SOON" ? "selected" : ""}`}
          onClick={() => setAttentionFilter(attentionFilter === "DUE_SOON" ? "ALL" : "DUE_SOON")}>
          <span className="es-summary-icon"><Clock3 size={19} /></span>
          <span className="es-summary-copy"><strong>{dueSoonCount}</strong><small>Due within 24 hours</small></span>
        </button>
        <div className="es-summary-card es-blue">
          <span className="es-summary-icon"><ShieldAlert size={19} /></span>
          <span className="es-summary-copy"><strong>{attentionItems.length}</strong><small>Requiring attention</small></span>
        </div>
      </section>

      <section className="es-workspace">
        <div className="es-workspace-heading">
          <div>
            <h2>Priority grievance records</h2>
            <p>Cases ordered by SLA urgency. Select a record to review its details.</p>
          </div>
          <span>{filteredItems.length} shown · {totalItems} total records</span>
        </div>

        <div className="es-filter-panel">
          <div className="es-search">
            <Search size={16} />
            <input value={search} onChange={(event) => setSearch(event.target.value)}
              placeholder="Search reference, complaint or department..." />
            {search && <button onClick={() => setSearch("")} aria-label="Clear search"><X size={15} /></button>}
          </div>

          <div className="es-filter-row">
            <SearchableSelect label="Status" placeholder="All statuses" value={status}
              options={statusOptions} onChange={setStatus} />
            <SearchableSelect label="Priority" placeholder="All priorities" value={priority}
              options={priorityOptions} onChange={setPriority} />
            <SearchableSelect label="Category" placeholder="All categories" value={category}
              options={categories} onChange={setCategory} />
            {hasFilters && <button className="es-clear" onClick={clearFilters}>Clear filters</button>}
          </div>
        </div>

        {error && <div className="es-error"><AlertCircle size={17} />{error}
          <button onClick={() => void loadQueue()}>Retry</button></div>}

        <div className="es-table-wrap">
          <table className="es-table">
            <thead><tr>
              <th>REFERENCE ID</th><th>COMPLAINT</th><th>DEPARTMENT</th>
              <th>PRIORITY</th><th>STATUS</th><th>SLA DEADLINE</th><th>TIME REMAINING</th><th>ACTION</th>
            </tr></thead>
            <tbody>
              {!loading && filteredItems.map((item) => (
                <tr key={item.grievance_id}>
                  <td className="es-reference">{item.tracking_number}</td>
                  <td className="es-complaint">{item.title || "Untitled grievance"}</td>
                  <td>{item.department_name}</td>
                  <td><span className={`es-priority es-priority-${item.priority.toLowerCase()}`}>{item.priority}</span></td>
                  <td><span className="es-status">{item.status.replaceAll("_", " ")}</span></td>
                  <td>{formatDate(item.sla_due_at)}</td>
                  <td><span className={`es-sla ${item.is_overdue ? "overdue" : item.remaining_seconds <= DUE_SOON_SECONDS ? "due" : "safe"}`}>
                    {formatRemaining(item.remaining_seconds)}
                  </span></td>
                  <td><button className="es-view-button" onClick={() => void openDetails(item.grievance_id)}>
                    <Eye size={13} /> View
                  </button></td>
                </tr>
              ))}
            </tbody>
          </table>

          {loading && <div className="es-empty"><RefreshCw size={21} className="es-spin" /><strong>Loading priority records...</strong></div>}
          {!loading && !error && filteredItems.length === 0 && (
            <div className="es-empty">
              <CheckCircle2 size={28} />
              <strong>{attentionItems.length === 0 ? "No cases require immediate attention" : "No matching records"}</strong>
              <p>{attentionItems.length === 0 ? "No overdue, critical or approaching-deadline grievances were found in the loaded records." : "Try changing your filters or clearing the search."}</p>
              {hasFilters && <button onClick={clearFilters}>Clear filters</button>}
            </div>
          )}
        </div>

        <footer className="es-table-footer">
          <span>Showing {filteredItems.length} of {attentionItems.length} priority records · First {PAGE_SIZE} records checked</span>
          <span>Prioritised by SLA urgency</span>
        </footer>
      </section>

      <div className="es-note">
        <ShieldAlert size={16} />
        <span>Priority indicators are calculated from grievance status, priority and SLA deadline. They do not represent a formal administrative escalation decision.</span>
      </div>

      {(selectedDetail || detailLoading) && (
        <EscalationDetail detail={selectedDetail} loading={detailLoading}
          onClose={() => { setSelectedDetail(null); setDetailLoading(false); }} />
      )}
    </div>
  );
}


import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle, RefreshCw, Search, ClipboardList,
  Clock3, Activity, CheckCircle2, Copy, ArrowUpDown,
  RotateCcw, X
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import {
  staffApi,
  type GrievanceStatus,
  type GrievancePriority,
  type StaffGrievanceQueueItem,
} from "../../api/staff";
import {
  supervisorApiErrorMessage,
  supervisorCaseLabel,
} from "./supervisor-api-error";
import "./supervisor-pages.css";

type SortKey = "reference" | "priority" | "sla";
type SortDirection = "asc" | "desc";

const STATUSES = [
  "ALL", "SUBMITTED", "ASSIGNED", "IN_PROGRESS",
  "RESOLVED", "REOPENED", "CLOSED"
] as const;

export default function GrievanceMonitoring() {
  const navigate = useNavigate();
  const { departmentId } = useSupervisorDepartment();

  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<GrievanceStatus | "ALL">("ALL");
  const [priority, setPriority] = useState<GrievancePriority | "ALL">("ALL");
  const [overdue, setOverdue] = useState<"ALL" | "YES" | "NO">("ALL");
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("sla");
  const [sortDirection, setSortDirection] = useState<SortDirection>("asc");
  const [copied, setCopied] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) {
      setLoading(false);
      setError("No authorised supervisor department is available.");
      return;
    }

    setLoading(true);
    setError("");

    try {
      const response = await staffApi.getAllStaffQueue({
        department_id: departmentId,
        status: status === "ALL" ? undefined : status,
        priority: priority === "ALL" ? undefined : priority,
        overdue: overdue === "ALL" ? undefined : overdue === "YES",
      });

      setItems(response.items);
    } catch (caught) {
      setItems([]);
      setError(supervisorApiErrorMessage(
        caught,
        "Unable to load grievance monitoring records."
      ));
    } finally {
      setLoading(false);
    }
  }, [departmentId, status, priority, overdue]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const metrics = useMemo(() => ({
    total: items.filter(i => !["RESOLVED", "CLOSED"].includes(i.status)).length,
    submitted: items.filter(i => i.status === "SUBMITTED").length,
    assigned: items.filter(i => i.status === "ASSIGNED").length,
    inProgress: items.filter(i => i.status === "IN_PROGRESS").length,
    overdue: items.filter(i => i.is_overdue).length,
    dueSoon: items.filter(i =>
      !i.is_overdue &&
      i.remaining_seconds > 0 &&
      i.remaining_seconds <= 86400 &&
      !["RESOLVED", "CLOSED"].includes(i.status)
    ).length,
    resolved: items.filter(i => i.status === "RESOLVED").length,
  }), [items]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();

    const result = items.filter(item => {
      if (needle) {
        const values = [
          item.tracking_number,
          item.category,
          item.subcategory,
          item.taluka_name,
          item.active_assignment?.officer_display_name ?? "",
        ];

        if (!values.some(value => value.toLowerCase().includes(needle))) {
          return false;
        }
      }
      return true;
    });

    const priorityRank: Record<string, number> = {
      CRITICAL: 4, HIGH: 3, MEDIUM: 2, LOW: 1
    };

    return [...result].sort((a, b) => {
      let comparison = 0;

      if (sortKey === "reference") {
        comparison = a.tracking_number.localeCompare(b.tracking_number);
      } else if (sortKey === "priority") {
        comparison =
          (priorityRank[a.priority] ?? 0) -
          (priorityRank[b.priority] ?? 0);
      } else {
        comparison = a.remaining_seconds - b.remaining_seconds;
      }

      return sortDirection === "asc" ? comparison : -comparison;
    });
  }, [items, query, sortKey, sortDirection]);

  const resetFilters = () => {
    setStatus("ALL");
    setPriority("ALL");
    setOverdue("ALL");
    setQuery("");
  };

  const selectStatus = (value: string) => {
    setStatus(value as GrievanceStatus | "ALL");
  };

  const selectMetric = (value: GrievanceStatus | "ALL") => {
    setStatus(value);
    setOverdue("ALL");
  };

  const changeSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDirection(current => current === "asc" ? "desc" : "asc");
    } else {
      setSortKey(key);
      setSortDirection("asc");
    }
  };

  const copyReference = async (reference: string) => {
    try {
      await navigator.clipboard.writeText(reference);
      setCopied(reference);
      window.setTimeout(() => setCopied(""), 1800);
    } catch {
      setCopied("");
    }
  };

  const slaLabel = (item: StaffGrievanceQueueItem) => {
    if (item.is_overdue) return "Overdue";
    if (["RESOLVED", "CLOSED"].includes(item.status)) return "Completed";
    if (item.remaining_seconds <= 0) return "Due";

    const hours = Math.ceil(item.remaining_seconds / 3600);
    if (item.remaining_seconds <= 86400) return `Due in ${hours}h`;

    const days = Math.floor(hours / 24);
    return days > 0 ? `${days}d remaining` : `${hours}h remaining`;
  };

  const slaClass = (item: StaffGrievanceQueueItem) => {
    if (item.is_overdue) return "danger";
    if (["RESOLVED", "CLOSED"].includes(item.status)) return "complete";
    if (item.remaining_seconds <= 86400) return "warning";
    return "safe";
  };

  const hasFilters =
    status !== "ALL" || priority !== "ALL" ||
    overdue !== "ALL" || query.trim() !== "";

  return (
    <main className="supervisor-page grievance-monitoring-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">DEPARTMENT OVERSIGHT</div>
          <h1>Grievance <span>Monitoring</span></h1>
          <p>Department-wide grievance operations and service-level oversight.</p>
        </div>
        <button className="supervisor-button" onClick={() => void load()} disabled={loading}>
          <RefreshCw size={15} />
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </header>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18} />
          <span>{error}</span>
          <button onClick={() => void load()}>Retry</button>
        </div>
      )}

      <section className="grievance-monitor-metrics">

        <button className={`grievance-monitor-metric ${status === "ALL" ? "selected" : ""}`}
          onClick={() => selectMetric("ALL")}>
          <div className="grievance-monitor-metric-icon blue"><ClipboardList size={19}/></div>
          <span>Open grievances</span>
          <strong>{loading && !items.length ? "—" : metrics.total}</strong>
          <small>Non-terminal loaded records</small>
        </button>

        <button className={`grievance-monitor-metric ${status === "SUBMITTED" ? "selected" : ""}`}
          onClick={() => selectMetric("SUBMITTED")}>
          <div className="grievance-monitor-metric-icon amber"><Clock3 size={19}/></div>
          <span>Awaiting assignment</span>
          <strong>{loading && !items.length ? "—" : metrics.submitted}</strong>
          <small>Submitted grievances</small>
        </button>

        <button className={`grievance-monitor-metric ${status === "IN_PROGRESS" ? "selected" : ""}`}
          onClick={() => selectMetric("IN_PROGRESS")}>
          <div className="grievance-monitor-metric-icon teal"><Activity size={19}/></div>
          <span>In progress</span>
          <strong>{loading && !items.length ? "—" : metrics.inProgress}</strong>
          <small>Active officer workflow</small>
        </button>

        <button className={`grievance-monitor-metric ${overdue === "YES" ? "selected" : ""}`}
          onClick={() => { setStatus("ALL"); setOverdue("YES"); }}>
          <div className="grievance-monitor-metric-icon red"><AlertTriangle size={19}/></div>
          <span>Overdue</span>
          <strong>{loading && !items.length ? "—" : metrics.overdue}</strong>
          <small>Open cases past SLA</small>
        </button>

        <button className="grievance-monitor-metric"
          onClick={() => { setStatus("ALL"); setOverdue("NO"); }}>
          <div className="grievance-monitor-metric-icon amber"><Clock3 size={19}/></div>
          <span>Due within 24 hours</span>
          <strong>{loading && !items.length ? "—" : metrics.dueSoon}</strong>
          <small>Approaching SLA deadline</small>
        </button>

        <button className={`grievance-monitor-metric ${status === "RESOLVED" ? "selected" : ""}`}
          onClick={() => selectMetric("RESOLVED")}>
          <div className="grievance-monitor-metric-icon teal"><CheckCircle2 size={19}/></div>
          <span>Resolved</span>
          <strong>{loading && !items.length ? "—" : metrics.resolved}</strong>
          <small>Resolved loaded records</small>
        </button>

      </section>

      <section className="supervisor-panel grievance-monitor-panel">

        <div className="supervisor-panel-heading grievance-monitor-heading">
          <div>
            <h2>Department grievance register</h2>
            <p>{loading ? "Loading live records..." : `${filtered.length} displayed · ${items.length} loaded records`}</p>
          </div>
          <div className="grievance-register-live"><span/>Department queue</div>
        </div>

        <nav className="grievance-status-tabs" aria-label="Grievance status">
          {STATUSES.map(value => (
            <button
              key={value}
              type="button"
              className={status === value ? "active" : ""}
              onClick={() => selectStatus(value)}
            >
              {value === "ALL" ? "All" : value.replace("_", " ")}
            </button>
          ))}
        </nav>

        <div className="grievance-filter-area">

          <div className="grievance-search">
            <Search size={17}/>
            <input
              aria-label="Search grievances"
              placeholder="Search reference, category, taluka or officer..."
              value={query}
              onChange={e => setQuery(e.target.value)}
            />
            {query && (
              <button onClick={() => setQuery("")} aria-label="Clear search">
                <X size={15}/>
              </button>
            )}
          </div>

          <div className="grievance-filter-controls">
            <label>
              <span>Priority</span>
              <select value={priority} onChange={e => setPriority(e.target.value as GrievancePriority | "ALL")}>
                <option value="ALL">All priorities</option>
                <option value="CRITICAL">Critical</option>
                <option value="HIGH">High</option>
                <option value="MEDIUM">Medium</option>
                <option value="LOW">Low</option>
              </select>
            </label>

            <label>
              <span>SLA condition</span>
              <select value={overdue} onChange={e => setOverdue(e.target.value as "ALL" | "YES" | "NO")}>
                <option value="ALL">All conditions</option>
                <option value="YES">Overdue</option>
                <option value="NO">Not overdue</option>
              </select>
            </label>

            {hasFilters && (
              <button className="grievance-reset-button" onClick={resetFilters}>
                <RotateCcw size={14}/> Reset filters
              </button>
            )}
          </div>
        </div>

        {loading ? (
          <div className="supervisor-loading-state">
            <RefreshCw size={20} className="grievance-loading-icon"/>
            Loading department grievance records...
          </div>
        ) : error ? (
          <div className="supervisor-empty">
            <AlertTriangle size={25}/>
            <h3>Records unavailable</h3>
            <p>Retry to retrieve the authorised department queue.</p>
          </div>
        ) : filtered.length === 0 ? (
          <div className="supervisor-empty">
            <Search size={25}/>
            <h3>No matching grievances</h3>
            <p>Change the selected filters or search terms.</p>
            {hasFilters && <button className="supervisor-button" onClick={resetFilters}>Clear filters</button>}
          </div>
        ) : (
          <div className="supervisor-table-wrap grievance-register-table-wrap">
            <table className="supervisor-table grievance-register-table">
              <thead>
                <tr>
                  <th>
                    <button className="grievance-sort-button" onClick={() => changeSort("reference")}>
                      Reference <ArrowUpDown size={12}/>
                    </button>
                  </th>
                  <th>Category / Location</th>
                  <th>Assigned officer</th>
                  <th>
                    <button className="grievance-sort-button" onClick={() => changeSort("priority")}>
                      Priority <ArrowUpDown size={12}/>
                    </button>
                  </th>
                  <th>Workflow status</th>
                  <th>
                    <button className="grievance-sort-button" onClick={() => changeSort("sla")}>
                      SLA condition <ArrowUpDown size={12}/>
                    </button>
                  </th>
                  <th>Action</th>
                </tr>
              </thead>

              <tbody>
                {filtered.map(item => (
                  <tr key={item.grievance_id}>
                    <td>
                      <div className="grievance-reference-copy">
                        <span className="supervisor-reference">{item.tracking_number}</span>
                        <button
                          title="Copy reference"
                          aria-label={`Copy ${item.tracking_number}`}
                          onClick={() => void copyReference(item.tracking_number)}
                        >
                          {copied === item.tracking_number
                            ? <CheckCircle2 size={13}/>
                            : <Copy size={13}/>}
                        </button>
                      </div>
                    </td>

                    <td>
                      <div className="supervisor-table-title">{supervisorCaseLabel(item)}</div>
                      <div className="supervisor-table-sub">{item.taluka_name}</div>
                    </td>

                    <td>
                      <div className="grievance-officer-cell">
                        <span className="grievance-officer-indicator"/>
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
                      <span className={`grievance-sla-badge ${slaClass(item)}`}>
                        <span/>{slaLabel(item)}
                      </span>
                    </td>

                    <td>
                      <button className="supervisor-button grievance-manage-button"
                        onClick={() => navigate("/supervisor/assignments")}>
                        Manage
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {!loading && !error && filtered.length > 0 && (
          <footer className="grievance-register-footer">
            <span>Showing {filtered.length} of {items.length} loaded records</span>
            <span>Department-scoped view · Sensitive content protected</span>
          </footer>
        )}
      </section>

      <div className="grievance-monitor-footnote">
        <CheckCircle2 size={15}/>
        <span>
          Monitoring is read-only. Assignment and reassignment require
          the authorised supervisor workflow.
        </span>
      </div>
    </main>
  );
}
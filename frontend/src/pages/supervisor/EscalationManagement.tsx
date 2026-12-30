import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Clock3,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type StaffGrievanceQueueItem } from "../../api/staff";
import {
  supervisorApiErrorMessage,
  supervisorCaseLabel,
} from "./supervisor-api-error";
import "./supervisor-pages.css";

type RiskFilter = "ALL" | "OVERDUE" | "CRITICAL" | "REOPENED" | "DUE_SOON";
type Risk = Exclude<RiskFilter, "ALL"> | "NORMAL";

const terminal = (status: string) =>
  status === "RESOLVED" || status === "CLOSED";

const dueSoon = (item: StaffGrievanceQueueItem) =>
  !terminal(item.status) &&
  !item.is_overdue &&
  item.remaining_seconds > 0 &&
  item.remaining_seconds <= 86400;

function riskOf(item: StaffGrievanceQueueItem): Risk {
  if (terminal(item.status)) return "NORMAL";
  if (item.is_overdue || item.remaining_seconds <= 0) return "OVERDUE";
  if (item.priority === "CRITICAL") return "CRITICAL";
  if (item.status === "REOPENED") return "REOPENED";
  if (dueSoon(item)) return "DUE_SOON";
  return "NORMAL";
}

function riskLabel(risk: Risk) {
  return {
    OVERDUE: "SLA overdue",
    CRITICAL: "Critical priority",
    REOPENED: "Reopened grievance",
    DUE_SOON: "Due within 24 hours",
    NORMAL: "Standard monitoring",
  }[risk];
}

function remaining(seconds: number) {
  if (seconds <= 0) return "Overdue";
  const hours = Math.ceil(seconds / 3600);
  return hours < 24 ? `${hours}h remaining` : `${Math.ceil(hours / 24)}d remaining`;
}

const filters: ReadonlyArray<[RiskFilter, string]> = [
  ["ALL", "All candidates"],
  ["OVERDUE", "Overdue"],
  ["CRITICAL", "Critical"],
  ["REOPENED", "Reopened"],
  ["DUE_SOON", "Due soon"],
];

export default function EscalationManagement() {
  const { departmentId } = useSupervisorDepartment();
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RiskFilter>("ALL");

  const load = useCallback(async () => {
    if (!departmentId) {
      setItems([]);
      setLoading(false);
      setError("No authorised supervisor department is available.");
      return;
    }

    setRefreshing(true);
    setError("");

    try {
      const response = await staffApi.getAllStaffQueue({
        department_id: departmentId,
      });
      setItems(response.items);
    } catch (caught) {
      setItems([]);
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to load department risk indicators.",
        ),
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [departmentId]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const candidates = useMemo(
    () =>
      items
        .filter((item) => riskOf(item) !== "NORMAL")
        .sort((a, b) => a.remaining_seconds - b.remaining_seconds),
    [items],
  );

  const metrics = useMemo(
    () => ({
      overdue: items.filter(
        (item) => !terminal(item.status) &&
          (item.is_overdue || item.remaining_seconds <= 0),
      ).length,
      critical: items.filter(
        (item) => !terminal(item.status) && item.priority === "CRITICAL",
      ).length,
      reopened: items.filter((item) => item.status === "REOPENED").length,
      dueSoon: items.filter(dueSoon).length,
    }),
    [items],
  );

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return candidates.filter((item) => {
      const risk = riskOf(item);
      const text = [
        item.tracking_number,
        item.category,
        item.taluka_name,
        item.active_assignment?.officer_display_name ?? "",
      ]
        .join(" ")
        .toLowerCase();
      return (filter === "ALL" || risk === filter) &&
        (!needle || text.includes(needle));
    });
  }, [candidates, filter, query]);

  const metricCards = [
    {
      label: "Review candidates",
      value: candidates.length,
      note: "Records requiring additional review",
      icon: Activity,
      color: "blue",
    },
    {
      label: "Overdue grievances",
      value: metrics.overdue,
      note: "Records past SLA",
      icon: AlertTriangle,
      color: "red",
    },
    {
      label: "Critical priority",
      value: metrics.critical,
      note: "Critical-priority records",
      icon: ShieldAlert,
      color: "orange",
    },
    {
      label: "Reopened cases",
      value: metrics.reopened,
      note: "Returned to workflow",
      icon: RotateCcw,
      color: "purple",
    },
    {
      label: "Due within 24 hours",
      value: metrics.dueSoon,
      note: "Approaching SLA deadline",
      icon: Clock3,
      color: "amber",
    },
  ];

  return (
    <main className="supervisor-page escalation-page">
      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">RISK &amp; INTERVENTION</div>
          <h1>Escalation <span>Management</span></h1>
          <p>
            Identify time-sensitive grievances and monitor departmental risk
            indicators.
          </p>
        </div>
        <button
          className="supervisor-button"
          type="button"
          onClick={() => void load()}
          disabled={refreshing}
        >
          <RefreshCw size={15} className={refreshing ? "escalation-spin" : ""} />
          {refreshing ? "Refreshing..." : "Refresh"}
        </button>
      </header>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18} />
          <span>{error}</span>
          <button type="button" onClick={() => void load()}>Retry</button>
        </div>
      )}

      <section className="escalation-metrics">
        {metricCards.map((card) => {
          const Icon = card.icon;
          return (
            <article className="escalation-metric" key={card.label}>
              <div className="escalation-metric-top">
                <span>{card.label}</span>
                <div className={`escalation-icon ${card.color}`}>
                  <Icon size={18} />
                </div>
              </div>
              <strong>{error ? "--" : loading ? "..." : card.value}</strong>
              <small>{card.note}</small>
            </article>
          );
        })}
      </section>

      <section className="supervisor-panel escalation-register">
        <div className="supervisor-panel-heading">
          <div>
            <h2>Department risk register</h2>
            <p>
              {loading
                ? "Retrieving records..."
                : `${filtered.length} matching candidates`}
            </p>
          </div>
          <span className="escalation-live-label"><span />Department queue</span>
        </div>

        <div className="escalation-controls">
          <div className="escalation-search">
            <Search size={17} />
            <input
              aria-label="Search risk records"
              placeholder="Search reference, category, taluka or officer..."
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="escalation-filter-row">
            {filters.map(([value, label]) => (
              <button
                key={value}
                type="button"
                className={`escalation-filter ${filter === value ? "active" : ""}`}
                aria-pressed={filter === value}
                onClick={() => setFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {loading ? (
          <div className="supervisor-loading-state">
            Loading department risk records...
          </div>
        ) : error ? (
          <div className="supervisor-empty">
            <AlertTriangle size={25} />
            <h3>Risk records unavailable</h3>
            <p>Retry to retrieve the authorised department queue.</p>
          </div>
        ) : filtered.length === 0 ? (
          <div className="supervisor-empty">
            <ShieldCheck size={28} />
            <h3>
              {candidates.length === 0
                ? "No immediate risk indicators"
                : "No matching records"}
            </h3>
            <p>
              {candidates.length === 0
                ? "No overdue, critical, reopened or due-soon cases were identified in the loaded queue."
                : "Change the search term or risk filter."}
            </p>
          </div>
        ) : (
          <div className="supervisor-table-wrap">
            <table className="supervisor-table escalation-table">
              <thead>
                <tr>
                  <th>Grievance reference</th>
                  <th>Category / Location</th>
                  <th>Risk indicator</th>
                  <th>Priority</th>
                  <th>Workflow status</th>
                  <th>Assigned officer</th>
                  <th>SLA position</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((item) => {
                  const risk = riskOf(item);
                  return (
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
                        <span
                          className={`escalation-risk-badge ${risk.toLowerCase()}`}
                        >
                          <span />
                          {riskLabel(risk)}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`supervisor-status priority-${item.priority.toLowerCase()}`}
                        >
                          {item.priority}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`supervisor-status status-${item.status.toLowerCase()}`}
                        >
                          {item.status.replaceAll("_", " ")}
                        </span>
                      </td>
                      <td>
                        {item.active_assignment?.officer_display_name ||
                          "Unassigned"}
                      </td>
                      <td>
                        <span
                          className={`escalation-sla ${risk === "OVERDUE" ? "overdue" : ""}`}
                        >
                          {risk === "OVERDUE"
                            ? <AlertTriangle size={13} />
                            : <Clock3 size={13} />}
                          {remaining(item.remaining_seconds)}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <footer className="escalation-register-footer">
          <span>
            {loading
              ? "Loading records"
              : error
                ? "Records unavailable"
                : `${filtered.length} of ${candidates.length} candidates shown`}
          </span>
          <span>Derived from live queue · Not a formal escalation register</span>
        </footer>
      </section>

      <div className="escalation-governance">
        <ShieldCheck size={17} />
        <div>
          <strong>Human-supervised risk review</strong>
          <p>
            These indicators are derived from live grievance records. They do
            not represent formal escalation decisions. All workflow
            interventions remain subject to authorised supervisor review.
          </p>
        </div>
      </div>
    </main>
  );
}

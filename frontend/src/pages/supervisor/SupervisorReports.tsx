import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle, ArrowDownToLine, RefreshCw, Activity,
  CheckCircle2, Clock3, ShieldAlert, FileBarChart2
} from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type StaffGrievanceQueueItem } from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

const statuses = ["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED"];

export default function SupervisorReports() {
  const { departmentId } = useSupervisorDepartment();
  const [items, setItems] = useState<StaffGrievanceQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const load = useCallback(async () => {
    if (!departmentId) {
      setLoading(false);
      setError("No authorised supervisor department is available.");
      return;
    }

    setRefreshing(true);
    setError("");

    try {
      const response = await staffApi.getAllStaffQueue({
        department_id: departmentId
      });
      setItems(response.items);
      setLastUpdated(new Date());
    } catch (caught) {
      setError(supervisorApiErrorMessage(caught, "Unable to load reports data."));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [departmentId]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const metrics = useMemo(() => {
    const resolved = items.filter(i =>
      i.status === "RESOLVED" || i.status === "CLOSED"
    ).length;

    const overdue = items.filter(i => i.is_overdue).length;
    const critical = items.filter(i => i.priority === "CRITICAL").length;
    const sensitive = items.filter(i => i.is_sensitive || i.identity_hiding).length;

    const priorities = {
      critical,
      high: items.filter(i => i.priority === "HIGH").length,
      medium: items.filter(i => i.priority === "MEDIUM").length,
      low: items.filter(i => i.priority === "LOW").length
    };

    const statusEntries = statuses.map(status => ({
      status,
      value: items.filter(i => i.status === status).length
    }));

    const categoryMap = new Map<string, number>();

    items.forEach(item => {
      const category = item.category || "Uncategorised";
      categoryMap.set(category, (categoryMap.get(category) || 0) + 1);
    });

    const categories = [...categoryMap.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 6);

    return {
      resolved,
      overdue,
      critical,
      sensitive,
      priorities,
      statusEntries,
      categories,
      resolutionRate: items.length
        ? Math.round(resolved / items.length * 100)
        : 0
    };
  }, [items]);

  function exportCsv() {
    const rows = [
      ["Tracking number", "Category", "Status", "Priority", "Submitted", "Overdue"],
      ...items.map(i => [
        i.tracking_number,
        i.category,
        i.status,
        i.priority,
        i.submitted_at,
        i.is_overdue ? "Yes" : "No"
      ])
    ];

    const csv = rows.map(row =>
      row.map(value => `"${String(value ?? "").replace(/"/g, '""')}"`).join(",")
    ).join("\r\n");

    const url = URL.createObjectURL(
      new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" })
    );

    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "nyay-saathi-department-report.csv";
    anchor.click();

    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const cards = [
    {
      label: "Loaded records",
      value: items.length,
      note: "Current department queue",
      icon: FileBarChart2,
      tone: "blue"
    },
    {
      label: "Resolved / closed",
      value: metrics.resolved,
      note: `${metrics.resolutionRate}% resolution share`,
      icon: CheckCircle2,
      tone: "green"
    },
    {
      label: "Overdue grievances",
      value: metrics.overdue,
      note: "Records past SLA",
      icon: Clock3,
      tone: "red"
    },
    {
      label: "Critical priority",
      value: metrics.critical,
      note: "Critical-priority records",
      icon: ShieldAlert,
      tone: "orange"
    },
    {
      label: "Sensitive records",
      value: metrics.sensitive,
      note: "Protected handling indicators",
      icon: Activity,
      tone: "purple"
    }
  ];

  return (
    <main className="supervisor-page reports-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">OPERATIONAL INSIGHTS</div>
          <h1>Reports &amp; <span>Analytics</span></h1>
          <p>Department performance overview based on the currently loaded live queue.</p>
        </div>

        <div className="supervisor-header-actions">
          <button
            className="supervisor-button"
            onClick={() => void load()}
            disabled={refreshing}
          >
            <RefreshCw size={15} className={refreshing ? "reports-spin" : ""}/>
            {refreshing ? "Refreshing..." : "Refresh"}
          </button>

          <button
            className="supervisor-button primary"
            onClick={exportCsv}
            disabled={!items.length || loading || !!error}
          >
            <ArrowDownToLine size={15}/>
            Export CSV
          </button>
        </div>
      </header>

      <div className="reports-snapshot-strip">
        <span><Activity size={15}/> LIVE QUEUE SNAPSHOT</span>
        <span>
          {lastUpdated
            ? `Last updated ${lastUpdated.toLocaleString()}`
            : "Waiting for data"}
        </span>
      </div>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18}/>
          <span>{error}</span>
          <button onClick={() => void load()}>Retry</button>
        </div>
      )}

      <section className="reports-kpi-grid">
        {cards.map(card => {
          const Icon = card.icon;

          return (
            <article className="reports-kpi" key={card.label}>
              <div className="reports-kpi-heading">
                <span>{card.label}</span>
                <div className={`reports-kpi-icon ${card.tone}`}>
                  <Icon size={18}/>
                </div>
              </div>

              <strong>{loading || error ? "--" : card.value}</strong>
              <small>{card.note}</small>
            </article>
          );
        })}
      </section>

      {error ? (
        <section className="supervisor-panel">
          <div className="supervisor-empty">
            <AlertTriangle size={24}/>
            <h3>Analytics unavailable</h3>
            <p>Retry to load current authorised department records.</p>
          </div>
        </section>
      ) : (
        <>
          <section className="reports-analysis-grid">

            <article className="supervisor-panel reports-analysis-panel">
              <div className="supervisor-panel-heading">
                <div>
                  <h2>Workflow distribution</h2>
                  <p>Grievance count by current status</p>
                </div>
              </div>

              {loading ? (
                <div className="supervisor-loading-state">
                  Loading workflow data...
                </div>
              ) : (
                <div className="reports-bars">
                  {metrics.statusEntries.map(entry => {
                    const percentage = items.length
                      ? Math.round(entry.value / items.length * 100)
                      : 0;

                    return (
                      <div className="reports-bar-row" key={entry.status}>
                        <div className="reports-bar-label">
                          <span>{entry.status.replaceAll("_", " ")}</span>
                          <strong>
                            {entry.value} <small>({percentage}%)</small>
                          </strong>
                        </div>

                        <div className="reports-bar-track">
                          <div
                            className="reports-bar-fill"
                            style={{ width: `${percentage}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </article>

            <article className="supervisor-panel reports-analysis-panel">
              <div className="supervisor-panel-heading">
                <div>
                  <h2>Priority distribution</h2>
                  <p>Current queue by priority level</p>
                </div>
              </div>

              {loading ? (
                <div className="supervisor-loading-state">
                  Loading priority data...
                </div>
              ) : (
                <div className="reports-priority-list">
                  {[
                    { label: "Critical", value: metrics.priorities.critical, tone: "critical" },
                    { label: "High", value: metrics.priorities.high, tone: "high" },
                    { label: "Medium", value: metrics.priorities.medium, tone: "medium" },
                    { label: "Low", value: metrics.priorities.low, tone: "low" }
                  ].map(entry => (
                    <div className="reports-priority-row" key={entry.label}>
                      <span className={`reports-priority-dot ${entry.tone}`}/>
                      <span>{entry.label}</span>
                      <strong>{entry.value}</strong>
                      <small>
                        {items.length
                          ? Math.round(entry.value / items.length * 100)
                          : 0}%
                      </small>
                    </div>
                  ))}
                </div>
              )}

              <div className="reports-resolution-summary">
                <div>
                  <span>Resolution share</span>
                  <strong>
                    {loading ? "--" : `${metrics.resolutionRate}%`}
                  </strong>
                </div>

                <div className="reports-resolution-track">
                  <span style={{
                    width: `${loading ? 0 : metrics.resolutionRate}%`
                  }}/>
                </div>

                <small>
                  Resolved and closed records within the loaded queue.
                </small>
              </div>
            </article>

          </section>

          <section className="supervisor-panel reports-category-panel">
            <div className="supervisor-panel-heading">
              <div>
                <h2>Top grievance categories</h2>
                <p>Most represented categories in loaded records</p>
              </div>
            </div>

            {loading ? (
              <div className="supervisor-loading-state">
                Loading category data...
              </div>
            ) : metrics.categories.length ? (
              <div className="reports-category-grid">
                {metrics.categories.map(([name, count], index) => (
                  <div className="reports-category-item" key={name}>
                    <span className="reports-category-index">
                      {String(index + 1).padStart(2, "0")}
                    </span>

                    <div>
                      <strong>{name}</strong>
                      <small>
                        {count} {count === 1 ? "record" : "records"}
                      </small>
                    </div>

                    <b>
                      {items.length
                        ? Math.round(count / items.length * 100)
                        : 0}%
                    </b>
                  </div>
                ))}
              </div>
            ) : (
              <div className="supervisor-empty">
                <FileBarChart2 size={24}/>
                <h3>No category data</h3>
                <p>No records are available in the loaded queue.</p>
              </div>
            )}
          </section>
        </>
      )}

      <div className="reports-governance-note">
        <ShieldAlert size={17}/>
        <p>
          <strong>Reporting scope:</strong> These metrics are calculated from
          the currently loaded department queue. They are not historical trends,
          full-period SLA statistics or audited performance reports.
        </p>
      </div>

    </main>
  );
}
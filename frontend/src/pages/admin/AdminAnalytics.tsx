import { useQuery } from "@tanstack/react-query";
import { Download, RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import "./admin-pages.css";

function csvCell(value: string | number): string {
  const s = String(value);
  return `"${s.replaceAll('"', '""')}"`;
}

export default function AdminAnalytics() {
  const query = useQuery({
    queryKey: ["admin", "analytics"],
    queryFn: adminApi.getAnalytics,
  });
  const d = query.data;

  const exportCsv = () => {
    if (!d) return;
    const lines = [
      ["Department ID", "Department Name", "Total", "Pending", "In Progress", "Resolved", "Overdue", "SLA Compliance %"].map(csvCell).join(","),
      ...d.by_department.map((dept) =>
        [
          dept.department_id,
          dept.department_name,
          dept.total_grievances,
          dept.pending_count,
          dept.in_progress_count,
          dept.resolved_closed_count,
          dept.overdue_count,
          dept.compliance_percentage.toFixed(1),
        ].map(csvCell).join(","),
      ),
    ];
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "nyay-saathi-department-analytics.csv";
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">DISTRICT PERFORMANCE &amp; COMPLIANCE</div>
          <h1>Reports &amp; Analytics</h1>
          <p>Authoritative SQL aggregations across departments, statuses, priorities, and Nanded talukas.</p>
        </div>
        <div className="admin-header-actions">
          <button type="button" className="admin-btn" disabled={!d} onClick={exportCsv}>
            <Download size={14} /> Export CSV
          </button>
          <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
            <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
          </button>
        </div>
      </div>

      {query.isLoading ? (
        <div className="admin-card"><div className="admin-loading">Computing district analytics...</div></div>
      ) : query.isError ? (
        <div className="admin-alert error"><span>{extractAdminApiError(query.error).message}</span></div>
      ) : d ? (
        <>
          <div className="admin-grid-2">
            <section className="admin-card">
              <div className="admin-card-header"><h2>By Status</h2></div>
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead><tr><th>Status</th><th>Count</th><th>Overdue</th><th>Resolved</th></tr></thead>
                  <tbody>
                    {d.by_status.length === 0 ? (
                      <tr><td colSpan={4} className="admin-empty">No data yet.</td></tr>
                    ) : d.by_status.map((row) => (
                      <tr key={row.label}>
                        <td><strong>{row.label.replaceAll("_", " ")}</strong></td>
                        <td>{row.count}</td>
                        <td>{row.overdue_count}</td>
                        <td>{row.resolved_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="admin-card">
              <div className="admin-card-header"><h2>By Priority</h2></div>
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead><tr><th>Priority</th><th>Count</th><th>Overdue</th><th>Resolved</th></tr></thead>
                  <tbody>
                    {d.by_priority.length === 0 ? (
                      <tr><td colSpan={4} className="admin-empty">No data yet.</td></tr>
                    ) : d.by_priority.map((row) => (
                      <tr key={row.label}>
                        <td><strong>{row.label}</strong></td>
                        <td>{row.count}</td>
                        <td>{row.overdue_count}</td>
                        <td>{row.resolved_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          <section className="admin-card">
            <div className="admin-card-header"><h2>By Taluka (Nanded District)</h2></div>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead><tr><th>Taluka</th><th>Total</th><th>Overdue</th><th>Resolved</th></tr></thead>
                <tbody>
                  {d.by_taluka.length === 0 ? (
                    <tr><td colSpan={4} className="admin-empty">No data yet.</td></tr>
                  ) : d.by_taluka.map((row) => (
                    <tr key={row.label}>
                      <td><strong>{row.label}</strong></td>
                      <td>{row.count}</td>
                      <td style={{ color: row.overdue_count > 0 ? "#b42318" : undefined }}>{row.overdue_count}</td>
                      <td>{row.resolved_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}

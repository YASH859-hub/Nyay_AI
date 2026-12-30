import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import "./admin-pages.css";

export default function AdminDepartments() {
  const query = useQuery({
    queryKey: ["admin", "departments"],
    queryFn: adminApi.listDepartments,
  });

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">DEPARTMENT DIRECTORY &amp; PERFORMANCE</div>
          <h1>Departments</h1>
          <p>Review district-wide staffing counts, open backlogs, overdue cases, and SLA compliance per department.</p>
        </div>
        <button type="button" className="admin-btn" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw size={14} className={query.isFetching ? "admin-spin" : ""} /> Refresh
        </button>
      </div>

      <section className="admin-card">
        {query.isLoading ? (
          <div className="admin-loading">Loading departments...</div>
        ) : query.isError ? (
          <div className="admin-empty">{extractAdminApiError(query.error).message}</div>
        ) : (query.data?.length ?? 0) === 0 ? (
          <div className="admin-empty">No departments found.</div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>Department</th>
                  <th>Jurisdiction</th>
                  <th>Officers</th>
                  <th>Supervisors</th>
                  <th>Total</th>
                  <th>Pending</th>
                  <th>In Progress</th>
                  <th>Resolved</th>
                  <th>Overdue</th>
                  <th>SLA %</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {query.data!.map((d) => (
                  <tr key={d.department_id}>
                    <td>
                      <strong>{d.department_name}</strong>
                      <span className="admin-subtext admin-mono">{d.department_id}</span>
                    </td>
                    <td>{d.jurisdiction_type || "—"}</td>
                    <td>{d.active_officers}</td>
                    <td>{d.active_supervisors}</td>
                    <td>{d.total_grievances}</td>
                    <td>{d.pending_count}</td>
                    <td>{d.in_progress_count}</td>
                    <td>{d.resolved_closed_count}</td>
                    <td style={{ color: d.overdue_count > 0 ? "#b42318" : undefined, fontWeight: 700 }}>{d.overdue_count}</td>
                    <td>
                      <span className={`admin-badge ${d.compliance_percentage >= 80 ? "green" : d.compliance_percentage >= 60 ? "amber" : "red"}`}>
                        {d.compliance_percentage.toFixed(1)}%
                      </span>
                    </td>
                    <td>
                      <Link to={`/admin/grievances?department_id=${encodeURIComponent(d.department_id)}`} className="admin-btn compact">
                        View Cases
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

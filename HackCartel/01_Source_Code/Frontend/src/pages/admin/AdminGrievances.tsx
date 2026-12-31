import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import {
  formatAdminDate,
  humanizeEnum,
  priorityBadgeTone,
  statusBadgeTone,
} from "./adminUi";
import "./admin-pages.css";

export default function AdminGrievances() {
  const [searchParams] = useSearchParams();
  const [search, setSearch] = useState("");
  const [departmentId, setDepartmentId] = useState(searchParams.get("department_id") || "");
  const [status, setStatus] = useState(searchParams.get("status") || "");
  const [priority, setPriority] = useState(searchParams.get("priority") || "");
  const [slaState, setSlaState] = useState(searchParams.get("sla_state") || "");
  const [dateFrom, setDateFrom] = useState(searchParams.get("date_from") || "");
  const [dateTo, setDateTo] = useState(searchParams.get("date_to") || "");
  const [humanReviewOnly, setHumanReviewOnly] = useState(
    searchParams.get("human_review_required") === "true",
  );
  const [page, setPage] = useState(1);

  const departmentsQuery = useQuery({
    queryKey: ["admin", "departments"],
    queryFn: adminApi.listDepartments,
  });

  const grievancesQuery = useQuery({
    queryKey: [
      "admin",
      "grievances",
      page,
      search,
      departmentId,
      status,
      priority,
      slaState,
      dateFrom,
      dateTo,
      humanReviewOnly,
    ],
    queryFn: () =>
      adminApi.listGrievances({
        page,
        page_size: 20,
        search: search.trim() || undefined,
        department_id: departmentId || undefined,
        status: status || undefined,
        priority: priority || undefined,
        sla_state: slaState || undefined,
        date_from: dateFrom ? `${dateFrom}T00:00:00Z` : undefined,
        date_to: dateTo ? `${dateTo}T23:59:59Z` : undefined,
        human_review_required: humanReviewOnly ? true : undefined,
      }),
  });

  const items = grievancesQuery.data?.items ?? [];

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">DISTRICT GRIEVANCE REGISTRY</div>
          <h1>All Grievances</h1>
          <p>
            Search and monitor every district grievance with automatic privacy masking for sensitive and identity-hidden cases.
          </p>
        </div>
      </div>

      <section className="admin-card">
        <div className="admin-toolbar">
          <input
            type="search"
            className="admin-input admin-search-input"
            placeholder="Search tracking #, title, department, taluka..."
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
          />
          <select className="admin-select" value={departmentId} onChange={(e) => { setDepartmentId(e.target.value); setPage(1); }}>
            <option value="">All departments</option>
            {(departmentsQuery.data ?? []).map((d) => (
              <option key={d.department_id} value={d.department_id}>{d.department_name}</option>
            ))}
          </select>
          <select className="admin-select" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">All statuses</option>
            <option value="PENDING_ACTION">Pending Action</option>
            <option value="SUBMITTED">Submitted</option>
            <option value="ASSIGNED">Assigned</option>
            <option value="IN_PROGRESS">In Progress</option>
            <option value="REOPENED">Reopened</option>
            <option value="RESOLVED_CLOSED">Resolved / Closed</option>
            <option value="RESOLVED">Resolved</option>
            <option value="CLOSED">Closed</option>
          </select>
          <select className="admin-select" value={priority} onChange={(e) => { setPriority(e.target.value); setPage(1); }}>
            <option value="">All priorities</option>
            <option value="CRITICAL">Critical</option>
            <option value="HIGH">High</option>
            <option value="MEDIUM">Medium</option>
            <option value="LOW">Low</option>
          </select>
          <select className="admin-select" value={slaState} onChange={(e) => { setSlaState(e.target.value); setPage(1); }}>
            <option value="">All SLA states</option>
            <option value="OVERDUE">Overdue</option>
            <option value="DUE_SOON">Due Soon (24h)</option>
            <option value="WITHIN_SLA">Within SLA</option>
          </select>
          <input
            type="date"
            className="admin-input"
            aria-label="Submitted from date"
            title="Submitted from date"
            value={dateFrom}
            onChange={(e) => { setDateFrom(e.target.value); setPage(1); }}
            style={{ width: 150 }}
          />
          <input
            type="date"
            className="admin-input"
            aria-label="Submitted to date"
            title="Submitted to date"
            value={dateTo}
            onChange={(e) => { setDateTo(e.target.value); setPage(1); }}
            style={{ width: 150 }}
          />
          <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 600 }}>
            <input
              type="checkbox"
              checked={humanReviewOnly}
              onChange={(e) => { setHumanReviewOnly(e.target.checked); setPage(1); }}
            />
            Human Review Only
          </label>
        </div>

        {grievancesQuery.isLoading ? (
          <div className="admin-loading">Loading district grievances...</div>
        ) : grievancesQuery.isError ? (
          <div className="admin-empty">{extractAdminApiError(grievancesQuery.error).message}</div>
        ) : items.length === 0 ? (
          <div className="admin-empty">No grievances match the selected filters.</div>
        ) : (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>Tracking #</th>
                    <th>Grievance</th>
                    <th>Department</th>
                    <th>Officer</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>SLA Deadline</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((g) => (
                    <tr key={g.grievance_id}>
                      <td className="admin-mono">{g.tracking_number}</td>
                      <td>
                        <strong>
                          {(g.is_sensitive || g.identity_hiding) && (
                            <ShieldAlert size={13} color="#6d28d9" style={{ marginRight: 5, verticalAlign: "text-bottom" }} />
                          )}
                          {g.title}
                        </strong>
                        <span className="admin-subtext">{g.taluka_name} &bull; Filed {formatAdminDate(g.submitted_at)}</span>
                      </td>
                      <td>{g.department_name || g.department_id}</td>
                      <td>{g.assigned_officer_name || <span className="admin-badge amber">Unassigned</span>}</td>
                      <td><span className={`admin-badge ${priorityBadgeTone(g.priority)}`}>{g.priority}</span></td>
                      <td><span className={`admin-badge ${statusBadgeTone(g.status)}`}>{humanizeEnum(g.status)}</span></td>
                      <td style={{ color: g.is_overdue ? "#b42318" : undefined, fontWeight: g.is_overdue ? 700 : 500 }}>
                        {formatAdminDate(g.sla_due_at)}
                        {g.is_overdue && <span className="admin-subtext" style={{ color: "#b42318" }}>Overdue</span>}
                      </td>
                      <td>
                        <Link to={`/admin/grievances/${g.grievance_id}`} className="admin-btn compact">
                          View Timeline
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="admin-pagination">
              <span>
                Page {grievancesQuery.data?.page} of {grievancesQuery.data?.total_pages} ({grievancesQuery.data?.total_items} total)
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button type="button" className="admin-btn compact" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
                <button type="button" className="admin-btn compact" disabled={page >= (grievancesQuery.data?.total_pages ?? 1)} onClick={() => setPage((p) => p + 1)}>Next</button>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

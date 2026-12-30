import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  FileText,
  Flame,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Users,
} from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { useAuth } from "../../auth/AuthContext";
import {
  formatAdminDate,
  formatAdminDateTime,
  getGreetingLabel,
  humanizeEnum,
  priorityBadgeTone,
  statusBadgeTone,
} from "./adminUi";
import "./admin-pages.css";

export default function AdminDashboard() {
  const { user } = useAuth();
  const dashboardQuery = useQuery({
    queryKey: ["admin", "dashboard"],
    queryFn: adminApi.getDashboard,
  });

  const data = dashboardQuery.data;
  const kpis = data?.kpis;
  const sla = data?.sla_overview;
  const adminName = user?.display_name?.trim() || "Administrator";
  const err = dashboardQuery.error ? extractAdminApiError(dashboardQuery.error) : null;

  const pct = (value: number) =>
    kpis && kpis.total_grievances > 0
      ? `${Math.min(100, Math.round((value / kpis.total_grievances) * 100))}%`
      : "0%";

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">ADMINISTRATION WORKSPACE</div>
          <h1>{getGreetingLabel()}, {adminName}</h1>
          <p>
            Monitor district-wide grievances, departmental performance and pending administrative actions.
          </p>
        </div>
        <div className="admin-header-actions">
          {data?.generated_at && (
            <span className="admin-updated-at">
              Last updated: {formatAdminDateTime(data.generated_at)}
            </span>
          )}
          <button
            type="button"
            className="admin-btn"
            disabled={dashboardQuery.isFetching}
            onClick={() => void dashboardQuery.refetch()}
          >
            <RefreshCw size={14} className={dashboardQuery.isFetching ? "admin-spin" : ""} />
            Refresh Data
          </button>
        </div>
      </div>

      {err && (
        <div className="admin-alert error" role="alert">
          <span>{err.message}</span>
          <button
            type="button"
            className="admin-btn compact"
            onClick={() => void dashboardQuery.refetch()}
          >
            Retry
          </button>
        </div>
      )}

      {dashboardQuery.isLoading ? (
        <div className="admin-card">
          <div className="admin-loading">Loading authoritative district metrics...</div>
        </div>
      ) : data && kpis && sla ? (
        <>
          <section className="admin-kpi-grid" aria-label="Primary grievance totals">
            <Link to="/admin/grievances" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Total Grievances</span>
                <span className="admin-kpi-icon navy"><FileText size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.total_grievances}</div>
              <div className="admin-kpi-foot">All district records</div>
            </Link>

            <Link to="/admin/grievances?status=PENDING_ACTION" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Pending Action</span>
                <span className="admin-kpi-icon amber"><Clock3 size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.pending_action}</div>
              <div className="admin-kpi-foot">Submitted, assigned &amp; reopened</div>
            </Link>

            <Link to="/admin/grievances?status=IN_PROGRESS" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>In Progress</span>
                <span className="admin-kpi-icon blue"><RefreshCw size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.in_progress}</div>
              <div className="admin-kpi-foot">Actively being resolved</div>
            </Link>

            <Link to="/admin/grievances?status=RESOLVED_CLOSED" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Resolved / Closed</span>
                <span className="admin-kpi-icon green"><CheckCircle2 size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.resolved_closed}</div>
              <div className="admin-kpi-foot">Completed lifecycle cases</div>
            </Link>
          </section>

          <section className="admin-kpi-grid" aria-label="SLA and governance totals">
            <Link to="/admin/grievances?sla_state=OVERDUE" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Overdue Grievances</span>
                <span className="admin-kpi-icon red"><AlertTriangle size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.overdue_grievances}</div>
              <div className="admin-kpi-foot">Past SLA deadline</div>
            </Link>

            <Link to="/admin/escalations" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Escalated Cases</span>
                <span className="admin-kpi-icon amber"><Flame size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.escalated_cases}</div>
              <div className="admin-kpi-foot">Overdue, critical or reopened</div>
            </Link>

            <Link to="/admin/grievances?human_review_required=true" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Awaiting Human Review</span>
                <span className="admin-kpi-icon purple"><ShieldAlert size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.awaiting_human_review}</div>
              <div className="admin-kpi-foot">Sensitive / protected review</div>
            </Link>

            <Link to="/admin/staff?role=STAFF&is_active=true" className="admin-kpi-card">
              <div className="admin-kpi-top">
                <span>Active Staff</span>
                <span className="admin-kpi-icon teal"><Users size={16} /></span>
              </div>
              <div className="admin-kpi-value">{kpis.active_staff}</div>
              <div className="admin-kpi-foot">Active officers &amp; supervisors</div>
            </Link>
          </section>

          <div className="admin-two-col">
            <section className="admin-card">
              <div className="admin-card-header">
                <div>
                  <h2>Recent Grievances</h2>
                  <p>Latest district filings across all departments</p>
                </div>
                <Link to="/admin/grievances" className="admin-link">View all &rarr;</Link>
              </div>
              {data.recent_grievances.length === 0 ? (
                <div className="admin-empty">No grievances found in the database yet.</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>Tracking #</th>
                        <th>Title</th>
                        <th>Department</th>
                        <th>Officer</th>
                        <th>Priority</th>
                        <th>Status</th>
                        <th>SLA Deadline</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.recent_grievances.map((g) => (
                        <tr key={g.grievance_id}>
                          <td className="admin-mono">{g.tracking_number}</td>
                          <td>
                            <strong>{g.title}</strong>
                            <span className="admin-subtext">{g.taluka_name}</span>
                          </td>
                          <td>{g.department_name || g.department_id}</td>
                          <td>{g.assigned_officer_name || <span className="admin-badge amber">Unassigned</span>}</td>
                          <td><span className={`admin-badge ${priorityBadgeTone(g.priority)}`}>{g.priority}</span></td>
                          <td><span className={`admin-badge ${statusBadgeTone(g.status)}`}>{humanizeEnum(g.status)}</span></td>
                          <td>
                            <span style={{ color: g.is_overdue ? "#b42318" : undefined, fontWeight: g.is_overdue ? 700 : 500 }}>
                              {formatAdminDate(g.sla_due_at)}
                            </span>
                          </td>
                          <td>
                            <Link className="admin-btn compact" to={`/admin/grievances/${g.grievance_id}`}>
                              Inspect
                            </Link>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="admin-card">
              <div className="admin-card-header">
                <div>
                  <h2>SLA Overview</h2>
                  <p>Compliance percentage across district cases</p>
                </div>
                <span className="admin-badge teal">{sla.compliance_percentage.toFixed(1)}%</span>
              </div>
              <div className="admin-card-body">
                <div className="admin-sla-list">
                  <div className="admin-sla-row">
                    <div className="admin-sla-label">
                      <span>Within SLA</span><strong>{sla.within_sla}</strong>
                    </div>
                    <div className="admin-progress-track">
                      <div className="admin-progress-fill green" style={{ width: pct(sla.within_sla) }} />
                    </div>
                  </div>
                  <div className="admin-sla-row">
                    <div className="admin-sla-label">
                      <span>Due Soon (24h)</span><strong>{sla.due_soon}</strong>
                    </div>
                    <div className="admin-progress-track">
                      <div className="admin-progress-fill amber" style={{ width: pct(sla.due_soon) }} />
                    </div>
                  </div>
                  <div className="admin-sla-row">
                    <div className="admin-sla-label">
                      <span>Overdue</span><strong>{sla.overdue}</strong>
                    </div>
                    <div className="admin-progress-track">
                      <div className="admin-progress-fill red" style={{ width: pct(sla.overdue) }} />
                    </div>
                  </div>
                  <div className="admin-sla-row">
                    <div className="admin-sla-label">
                      <span>Escalated</span><strong>{sla.escalated}</strong>
                    </div>
                    <div className="admin-progress-track">
                      <div className="admin-progress-fill blue" style={{ width: pct(sla.escalated) }} />
                    </div>
                  </div>
                </div>

                <div style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid #e6edf5" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7, fontSize: 12, fontWeight: 700, color: "#002046" }}>
                    <ShieldCheck size={15} color="#006a63" /> Active Policy Version
                  </div>
                  {data.active_policy ? (
                    <div style={{ marginTop: 6, fontSize: 12, color: "#4f6177" }}>
                      <strong>{data.active_policy.policy_version}</strong> &bull; {data.active_policy.category_count} categories, {data.active_policy.department_count} departments
                      <div className="admin-subtext">
                        Revision: {data.active_policy.policy_revision.slice(0, 14)}
                      </div>
                    </div>
                  ) : (
                    <p className="admin-subtext" style={{ marginTop: 6 }}>
                      Policy snapshot metadata unavailable.
                    </p>
                  )}
                  <Link to="/admin/policies" className="admin-link" style={{ display: "inline-block", marginTop: 6 }}>
                    Manage policies &rarr;
                  </Link>
                </div>
              </div>
            </section>
          </div>

          <div className="admin-grid-2">
            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Department-wise Performance</h2>
                <Link to="/admin/departments" className="admin-link">All departments &rarr;</Link>
              </div>
              {data.department_performance.length === 0 ? (
                <div className="admin-empty">No departments found.</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>Department</th>
                        <th>Total</th>
                        <th>Open</th>
                        <th>Overdue</th>
                        <th>SLA %</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.department_performance.slice(0, 8).map((dept) => (
                        <tr key={dept.department_id}>
                          <td>
                            <strong>{dept.department_name}</strong>
                            <span className="admin-subtext">{dept.department_id} &bull; {dept.active_officers} officers</span>
                          </td>
                          <td>{dept.total_grievances}</td>
                          <td>{dept.pending_count + dept.in_progress_count}</td>
                          <td style={{ color: dept.overdue_count > 0 ? "#b42318" : undefined, fontWeight: 650 }}>
                            {dept.overdue_count}
                          </td>
                          <td>
                            <span className={`admin-badge ${dept.compliance_percentage >= 80 ? "green" : dept.compliance_percentage >= 60 ? "amber" : "red"}`}>
                              {dept.compliance_percentage.toFixed(1)}%
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Officer Workload</h2>
                <Link to="/admin/assignments" className="admin-link">Assign work &rarr;</Link>
              </div>
              {data.officer_workload.length === 0 ? (
                <div className="admin-empty">No active officer memberships found.</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>Officer</th>
                        <th>Dept</th>
                        <th>Active</th>
                        <th>Overdue</th>
                        <th>Resolved</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.officer_workload.slice(0, 8).map((o) => (
                        <tr key={o.membership_id}>
                          <td><strong>{o.display_name}</strong></td>
                          <td>{o.department_id}</td>
                          <td>{o.active_count}</td>
                          <td style={{ color: o.overdue_count > 0 ? "#b42318" : undefined, fontWeight: 650 }}>
                            {o.overdue_count}
                          </td>
                          <td>{o.resolved_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>

          <div className="admin-grid-2">
            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Cases Requiring Immediate Intervention</h2>
                <Link to="/admin/escalations" className="admin-link">Escalations &rarr;</Link>
              </div>
              {data.immediate_intervention.length === 0 ? (
                <div className="admin-empty">No overdue, critical, or reopened cases right now.</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>Tracking #</th>
                        <th>Issue</th>
                        <th>Level</th>
                        <th>Due</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.immediate_intervention.map((g) => (
                        <tr key={g.grievance_id}>
                          <td>
                            <Link className="admin-mono" to={`/admin/grievances/${g.grievance_id}`}>
                              {g.tracking_number}
                            </Link>
                          </td>
                          <td>{g.title}</td>
                          <td><span className="admin-badge red">{humanizeEnum(g.escalation_level)}</span></td>
                          <td>{formatAdminDate(g.sla_due_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Recent Administrative Activity</h2>
                <Link to="/admin/audit-logs" className="admin-link">Audit log &rarr;</Link>
              </div>
              {data.recent_audit_logs.length === 0 ? (
                <div className="admin-empty">No administrative actions recorded yet.</div>
              ) : (
                <div className="admin-card-body">
                  <div className="admin-timeline">
                    {data.recent_audit_logs.map((log) => (
                      <div className="admin-timeline-item" key={log.id}>
                        <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                          <strong style={{ fontSize: 12 }}>{humanizeEnum(log.action)}</strong>
                          <span className="admin-subtext">{formatAdminDateTime(log.occurred_at)}</span>
                        </div>
                        <div className="admin-subtext" style={{ marginTop: 3 }}>
                          {log.actor_display_name || "Admin"} &bull; {log.target_entity_type} &bull; {log.reason}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </section>
          </div>

          {data.recently_reopened.length > 0 && (
            <section className="admin-card">
              <div className="admin-card-header">
                <h2>Recently Reopened Grievances</h2>
              </div>
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>Tracking #</th>
                      <th>Title</th>
                      <th>Department</th>
                      <th>Officer</th>
                      <th>SLA Deadline</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.recently_reopened.map((g) => (
                      <tr key={g.grievance_id}>
                        <td>
                          <Link className="admin-mono" to={`/admin/grievances/${g.grievance_id}`}>
                            {g.tracking_number}
                          </Link>
                        </td>
                        <td>{g.title}</td>
                        <td>{g.department_name || g.department_id}</td>
                        <td>{g.assigned_officer_name || "Unassigned"}</td>
                        <td>{formatAdminDate(g.sla_due_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      ) : null}
    </div>
  );
}

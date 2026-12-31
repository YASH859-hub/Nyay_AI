import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  Clock3,
  RefreshCw,
  Users,
  ClipboardList,
  Activity,
  ShieldAlert,
} from "lucide-react";
import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import {
  staffApi,
  type DepartmentWorkloadSummary,
  type EligibleOfficerListResponse,
} from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function DepartmentOverview() {
  const { departmentId } = useSupervisorDepartment();

  const [workload, setWorkload] =
    useState<DepartmentWorkloadSummary | null>(null);

  const [officers, setOfficers] =
    useState<EligibleOfficerListResponse | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!departmentId) {
      setLoading(false);
      setError("No authorised supervisor department is available.");
      return;
    }

    setLoading(true);
    setError("");

    try {
      const [workloadResponse, officerResponse] = await Promise.all([
        staffApi.getDepartmentWorkload(departmentId),
        staffApi.listDepartmentOfficers(departmentId),
      ]);

      setWorkload(workloadResponse.data);
      setOfficers(officerResponse.data);
    } catch (caught) {
      setWorkload(null);
      setOfficers(null);
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to load department operations data."
        )
      );
    } finally {
      setLoading(false);
    }
  }, [departmentId]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const statusItems = workload
    ? [
        { label: "Submitted", value: workload.submitted_count },
        { label: "Assigned", value: workload.assigned_count },
        { label: "In Progress", value: workload.in_progress_count },
        { label: "Resolved", value: workload.resolved_count },
        { label: "Reopened", value: workload.reopened_count },
        { label: "Closed", value: workload.closed_count },
      ]
    : [];

  const maxStatus = Math.max(
    1,
    ...statusItems.map((item) => item.value)
  );

  return (
    <main className="supervisor-page department-overview">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">
            DEPARTMENT OPERATIONS
          </div>

          <h1>
            Department <span>Overview</span>
          </h1>

          <p>
            Operational capacity, grievance distribution and officer
            workload across your authorised department.
          </p>
        </div>

        <button
          className="supervisor-button"
          type="button"
          onClick={() => void load()}
          disabled={loading}
        >
          <RefreshCw size={15} />
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </header>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18} />
          <span>{error}</span>
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}

      {loading && !workload ? (
        <div className="supervisor-panel supervisor-loading-state">
          Loading live department operations...
        </div>
      ) : !workload ? (
        <div className="supervisor-panel supervisor-empty">
          <Building2 size={28} />
          <h3>Department information unavailable</h3>
          <p>Unable to retrieve the authorised department data.</p>
        </div>
      ) : (
        <>

          <section className="department-identity-panel">
            <div className="department-identity-icon">
              <Building2 size={25} />
            </div>

            <div className="department-identity-content">
              <span>AUTHORISED DEPARTMENT</span>
              <h2>{workload.department_name}</h2>
              <p>
                Department reference: {workload.department_id}
              </p>
            </div>

            <div className="department-authority-badge">
              <CheckCircle2 size={15} />
              Supervisor access
            </div>
          </section>

          <section className="supervisor-metric-grid department-kpis">

            <article className="supervisor-metric">
              <div className="supervisor-metric-top">
                <span>Open grievances</span>
                <div className="supervisor-metric-icon">
                  <ClipboardList size={18} />
                </div>
              </div>
              <strong>{workload.open_total}</strong>
              <small>Active departmental queue</small>
            </article>

            <article className="supervisor-metric">
              <div className="supervisor-metric-top">
                <span>Active officers</span>
                <div className="supervisor-metric-icon">
                  <Users size={18} />
                </div>
              </div>
              <strong>
                {officers?.total ?? workload.active_officer_count}
              </strong>
              <small>Eligible officer memberships</small>
            </article>

            <article className="supervisor-metric">
              <div className="supervisor-metric-top">
                <span>Overdue grievances</span>
                <div className="supervisor-metric-icon">
                  <Clock3 size={18} />
                </div>
              </div>
              <strong>{workload.overdue_open_count}</strong>
              <small>Open cases past SLA</small>
            </article>

            <article className="supervisor-metric">
              <div className="supervisor-metric-top">
                <span>Sensitive cases</span>
                <div className="supervisor-metric-icon">
                  <ShieldAlert size={18} />
                </div>
              </div>
              <strong>{workload.sensitive_open_count}</strong>
              <small>Restricted workflow cases</small>
            </article>

          </section>

          <div className="department-overview-grid">

            <section className="supervisor-panel department-workload-panel">

              <div className="supervisor-panel-heading">
                <div>
                  <h2>Grievance workload distribution</h2>
                  <p>
                    Current status counts from the department workload API.
                  </p>
                </div>
                <Activity size={19} />
              </div>

              <div className="department-status-grid">
                {statusItems.map((item) => (
                  <article
                    className="department-status-item"
                    key={item.label}
                  >
                    <div className="department-status-heading">
                      <span>{item.label}</span>
                      <strong>{item.value}</strong>
                    </div>

                    <div className="department-status-track">
                      <div
                        className="department-status-fill"
                        style={{
                          width: `${(item.value / maxStatus) * 100}%`,
                        }}
                      />
                    </div>

                    <small>Live records</small>
                  </article>
                ))}
              </div>

            </section>

            <section className="supervisor-panel department-sla-panel">

              <div className="supervisor-panel-heading">
                <div>
                  <h2>SLA monitoring</h2>
                  <p>Department service-level risk indicators.</p>
                </div>
                <AlertTriangle size={19} />
              </div>

              <div className="department-sla-content">

                <div className="department-sla-row">
                  <div>
                    <span className="department-sla-dot danger" />
                    <span>Overdue open</span>
                  </div>
                  <strong>{workload.overdue_open_count}</strong>
                </div>

                <div className="department-sla-row">
                  <div>
                    <span className="department-sla-dot warning" />
                    <span>Due within 24 hours</span>
                  </div>
                  <strong>{workload.due_within_24_hours_count}</strong>
                </div>

                <div className="department-sla-row">
                  <div>
                    <span className="department-sla-dot neutral" />
                    <span>Sensitive open</span>
                  </div>
                  <strong>{workload.sensitive_open_count}</strong>
                </div>

              </div>

              <div className="department-sla-note">
                <ShieldAlert size={16} />
                <span>
                  SLA indicators are informational. Workflow decisions
                  remain subject to authorised human review.
                </span>
              </div>

            </section>

          </div>

          <section className="supervisor-panel department-officer-panel">

            <div className="supervisor-panel-heading">
              <div>
                <h2>Department officer capacity</h2>
                <p>
                  Live eligible officer roster and assigned workload.
                </p>
              </div>

              <Users size={19} />
            </div>

            {!officers ? (
              <div className="supervisor-empty">
                <AlertTriangle size={24} />
                <h3>Officer roster unavailable</h3>
                <p>Officer information could not be retrieved.</p>
              </div>
            ) : officers.items.length === 0 ? (
              <div className="supervisor-empty">
                <Users size={24} />
                <h3>No active officers</h3>
                <p>
                  No eligible active officer memberships were returned
                  by the backend.
                </p>
              </div>
            ) : (
              <div className="supervisor-table-wrap">
                <table className="supervisor-table">
                  <thead>
                    <tr>
                      <th>Officer</th>
                      <th>Assigned</th>
                      <th>In Progress</th>
                      <th>Overdue</th>
                      <th>Total Active</th>
                      <th>Membership</th>
                    </tr>
                  </thead>

                  <tbody>
                    {officers.items.map((officer) => {
                      const name =
                        officer.display_name?.trim() || "Unnamed officer";

                      const initials = name
                        .split(/\s+/)
                        .slice(0, 2)
                        .map((part) => part.charAt(0).toUpperCase())
                        .join("");

                      return (
                        <tr key={officer.membership_id}>
                          <td>
                            <div className="department-officer-identity">
                              <div className="department-officer-avatar">
                                {initials}
                              </div>
                              <div>
                                <strong>{name}</strong>
                                <small>Department officer</small>
                              </div>
                            </div>
                          </td>

                          <td>{officer.active_assigned_count}</td>
                          <td>{officer.active_in_progress_count}</td>

                          <td>
                            <span
                              className={
                                officer.active_overdue_count > 0
                                  ? "department-overdue-value"
                                  : ""
                              }
                            >
                              {officer.active_overdue_count}
                            </span>
                          </td>

                          <td>
                            <strong>{officer.total_active_count}</strong>
                          </td>

                          <td>
                            <span className="department-membership-status">
                              <CheckCircle2 size={13} />
                              Active
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

          </section>

          <div className="department-overview-footnote">
            <ShieldAlert size={15} />
            <span>
              Department information is restricted to the authorised
              supervisor scope. Counts reflect the latest successful
              backend response.
            </span>
          </div>

        </>
      )}

    </main>
  );
}
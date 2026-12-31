import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, RefreshCw, Users, Search, ClipboardList,
  Activity, ClockAlert, UserRound, ShieldCheck
} from "lucide-react";

import { useSupervisorDepartment } from "../../auth/SupervisorDepartmentContext";
import { staffApi, type EligibleOfficerListResponse } from "../../api/staff";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

type SortMode = "workload" | "overdue" | "name";

export default function OfficerManagement() {
  const { departmentId } = useSupervisorDepartment();

  const [officers, setOfficers] =
    useState<EligibleOfficerListResponse | null>(null);

  const [initialLoading, setInitialLoading] = useState(true);
  const hasLoaded = useRef(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [sortMode, setSortMode] = useState<SortMode>("workload");

  const load = useCallback(async () => {
    if (!departmentId) {
      setInitialLoading(false);
      setError("No authorised supervisor department is available.");
      return;
    }

    const firstLoad = !hasLoaded.current;
    if (firstLoad) setInitialLoading(true);

    setRefreshing(true);
    setError("");

    try {
      const response = await staffApi.listDepartmentOfficers(departmentId);
      setOfficers(response.data);
      hasLoaded.current = true;
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to load active officer roster."
        )
      );
    } finally {
      setInitialLoading(false);
      setRefreshing(false);
    }
  }, [departmentId]);

  useEffect(() => {
    void Promise.resolve().then(load);
  }, [load]);

  const allOfficers = useMemo(() => officers?.items ?? [], [officers]);

  const totals = useMemo(() => allOfficers.reduce(
    (result, officer) => ({
      assigned: result.assigned + officer.active_assigned_count,
      inProgress: result.inProgress + officer.active_in_progress_count,
      overdue: result.overdue + officer.active_overdue_count,
    }),
    { assigned: 0, inProgress: 0, overdue: 0 }
  ), [allOfficers]);

  const filteredOfficers = useMemo(() => {
    const needle = query.trim().toLowerCase();

    return allOfficers
      .filter(officer =>
        (officer.display_name || "Unnamed officer")
          .toLowerCase().includes(needle)
      )
      .sort((a, b) => {
        if (sortMode === "name") {
          return (a.display_name || "").localeCompare(b.display_name || "");
        }

        if (sortMode === "overdue") {
          return b.active_overdue_count - a.active_overdue_count;
        }

        return (
          b.active_assigned_count + b.active_in_progress_count -
          a.active_assigned_count - a.active_in_progress_count
        );
      });
  }, [allOfficers, query, sortMode]);

  const totalWorkload = totals.assigned + totals.inProgress;

  const maxWorkload = Math.max(
    1,
    ...allOfficers.map(o => o.active_assigned_count + o.active_in_progress_count)
  );

  const displayValue = (value: number) =>
    initialLoading ? "..." : String(value);

  return (
    <main className="supervisor-page officer-management-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">DEPARTMENT WORKFORCE</div>
          <h1>Officer <span>Management</span></h1>
          <p>
            Monitor authorised officer memberships and current
            departmental grievance workload.
          </p>
        </div>

        <button
          className="supervisor-button"
          onClick={() => void load()}
          disabled={refreshing}
        >
          <RefreshCw size={15} className={refreshing ? "officer-spin" : ""}/>
          {refreshing ? "Refreshing" : "Refresh"}
        </button>
      </header>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18}/>
          <span>{error}</span>
          <button onClick={() => void load()}>Retry</button>
        </div>
      )}

      <section className="officer-overview-banner">
        <div className="officer-overview-icon">
          <ShieldCheck size={25}/>
        </div>

        <div>
          <span>SUPERVISOR WORKSPACE</span>
          <h2>Department workforce overview</h2>
          <p>
            Live workload information from the authorised department roster.
          </p>
        </div>

        <div className="officer-overview-count">
          <strong>{initialLoading ? "..." : officers?.total ?? 0}</strong>
          <span>Active memberships</span>
        </div>
      </section>

      <section className="officer-kpi-grid">

        {[
          {
            label: "Active officers",
            value: officers?.total ?? 0,
            description: "Eligible department memberships",
            icon: Users,
            color: "blue"
          },
          {
            label: "Assigned cases",
            value: totals.assigned,
            description: "Active assigned workload",
            icon: ClipboardList,
            color: "indigo"
          },
          {
            label: "In progress",
            value: totals.inProgress,
            description: "Cases under officer workflow",
            icon: Activity,
            color: "teal"
          },
          {
            label: "Overdue workload",
            value: totals.overdue,
            description: "Overdue assigned cases",
            icon: ClockAlert,
            color: "red"
          }
        ].map(metric => {
          const Icon = metric.icon;

          return (
            <article className="officer-kpi-card" key={metric.label}>
              <div className={`officer-kpi-icon ${metric.color}`}>
                <Icon size={19}/>
              </div>
              <span>{metric.label}</span>
              <strong>{displayValue(metric.value)}</strong>
              <small>{metric.description}</small>
            </article>
          );
        })}

      </section>

      <section className="officer-workforce-layout">

        <div className="supervisor-panel officer-directory-panel">

          <div className="supervisor-panel-heading officer-directory-heading">
            <div>
              <h2>Officer directory</h2>
              <p>
                {initialLoading
                  ? "Retrieving authorised officer memberships"
                  : `${filteredOfficers.length} of ${officers?.total ?? 0} active officers`}
              </p>
            </div>
            <Users size={19}/>
          </div>

          <div className="officer-directory-toolbar">
            <div className="officer-search">
              <Search size={17}/>
              <input
                value={query}
                onChange={e => setQuery(e.target.value)}
                placeholder="Search officer by name..."
                aria-label="Search officers"
              />
            </div>

            <label className="officer-sort-control">
              <span>Sort by</span>
              <select
                value={sortMode}
                onChange={e => setSortMode(e.target.value as SortMode)}
              >
                <option value="workload">Highest workload</option>
                <option value="overdue">Most overdue</option>
                <option value="name">Officer name</option>
              </select>
            </label>
          </div>

          {initialLoading ? (
            <div className="officer-skeleton-list" aria-label="Loading officers">
              {[1, 2, 3].map(i => (
                <div className="officer-skeleton-card" key={i}>
                  <div className="officer-skeleton-heading">
                    <div className="officer-skeleton-avatar"/>
                    <div className="officer-skeleton-lines">
                      <span/>
                      <span/>
                    </div>
                  </div>
                  <div className="officer-skeleton-stats">
                    <span/><span/><span/>
                  </div>
                </div>
              ))}
            </div>
          ) : !officers && error ? (
            <div className="supervisor-empty">
              <AlertTriangle size={25}/>
              <h3>Officer roster unavailable</h3>
              <p>Retry to retrieve current department memberships.</p>
            </div>
          ) : filteredOfficers.length === 0 ? (
            <div className="supervisor-empty">
              <UserRound size={25}/>
              <h3>{query ? "No matching officers" : "No active officers"}</h3>
              <p>
                {query
                  ? "Try another officer name."
                  : "The backend returned no eligible active officer memberships."}
              </p>
            </div>
          ) : (
            <div className="officer-directory-list">
              {filteredOfficers.map(officer => {
                const name = officer.display_name?.trim() || "Unnamed officer";

                const initials = name
                  .split(/\s+/)
                  .slice(0, 2)
                  .map(part => part[0]?.toUpperCase())
                  .join("");

                const workload =
                  officer.active_assigned_count +
                  officer.active_in_progress_count;

                return (
                  <article
                    className="officer-directory-card"
                    key={officer.membership_id}
                  >
                    <div className="officer-card-top">
                      <div className="officer-identity">
                        <div className="officer-avatar">{initials || "OF"}</div>
                        <div className="officer-identity-details">
                          <h3>{name}</h3>
                          <span>
                            <span className="officer-active-dot"/>
                            Active department officer
                          </span>
                        </div>
                      </div>

                      <div className="officer-workload-total">
                        <strong>{workload}</strong>
                        <span>Active workload</span>
                      </div>
                    </div>

                    <div className="officer-workload-breakdown">
                      <div>
                        <span>Assigned</span>
                        <strong>{officer.active_assigned_count}</strong>
                      </div>
                      <div>
                        <span>In progress</span>
                        <strong>{officer.active_in_progress_count}</strong>
                      </div>
                      <div className={officer.active_overdue_count > 0 ? "has-overdue" : ""}>
                        <span>Overdue</span>
                        <strong>{officer.active_overdue_count}</strong>
                      </div>
                    </div>

                    <div className="officer-workload-track">
                      <div
                        style={{
                          width: `${workload / maxWorkload * 100}%`
                        }}
                      />
                    </div>

                    <div className="officer-card-footer">
                      <span>Live backend workload</span>
                      <span>
                        {workload === 0 ? "No active workload" : `${workload} active cases`}
                      </span>
                    </div>
                  </article>
                );
              })}
            </div>
          )}

        </div>

        <aside className="officer-insight-column">

          <section className="supervisor-panel officer-distribution-panel">
            <div className="supervisor-panel-heading">
              <div>
                <h2>Workload distribution</h2>
                <p>Current officer workload breakdown</p>
              </div>
              <Activity size={18}/>
            </div>

            <div className="officer-distribution-content">
              <div className="officer-distribution-total">
                <strong>{displayValue(totalWorkload)}</strong>
                <span>Assigned and in-progress cases</span>
              </div>

              {[
                {
                  label: "Assigned",
                  value: totals.assigned,
                  color: ""
                },
                {
                  label: "In progress",
                  value: totals.inProgress,
                  color: "teal"
                }
              ].map(row => (
                <div className="officer-distribution-row" key={row.label}>
                  <div>
                    <span>{row.label}</span>
                    <strong>{displayValue(row.value)}</strong>
                  </div>
                  <div className={`officer-distribution-track ${row.color}`}>
                    <div
                      style={{
                        width: totalWorkload
                          ? `${row.value / totalWorkload * 100}%`
                          : "0%"
                      }}
                    />
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section className="supervisor-panel officer-attention-panel">
            <div className="supervisor-panel-heading">
              <div>
                <h2>Supervisor attention</h2>
                <p>Overdue workload indicators</p>
              </div>
              <AlertTriangle size={18}/>
            </div>

            <div className="officer-attention-content">
              <div className="officer-attention-number">
                <strong>{displayValue(totals.overdue)}</strong>
                <span>Overdue cases across listed officers</span>
              </div>

              {!initialLoading && totals.overdue > 0 ? (
                <div className="officer-attention-warning">
                  <AlertTriangle size={16}/>
                  Review overdue cases through the authorised grievance workflow.
                </div>
              ) : !initialLoading && (
                <div className="officer-attention-clear">
                  <ShieldCheck size={17}/>
                  No overdue workload reported by the roster.
                </div>
              )}
            </div>
          </section>

          <div className="officer-data-note">
            <ShieldCheck size={16}/>
            <span>
              Officer information is restricted to authorised supervisor access.
              Workload indicators are informational, not performance scores.
            </span>
          </div>

        </aside>
      </section>

    </main>
  );
}
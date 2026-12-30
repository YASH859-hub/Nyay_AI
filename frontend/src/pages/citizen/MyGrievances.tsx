import { useEffect, useMemo, useState } from "react";
import { ArrowRight, FolderOpen, RotateCcw } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import PriorityBadge from "../../components/citizen/PriorityBadge";
import StateNotice from "../../components/citizen/StateNotice";
import StatusBadge from "../../components/citizen/StatusBadge";
import {
  citizenApi,
  type CitizenGrievanceSummary,
} from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";

type StatusFilter = "ALL" | "SUBMITTED" | "IN_PROGRESS" | "RESOLVED" | "OVERDUE";
type SortOrder = "LATEST" | "OLDEST" | "PRIORITY";

const priorityOrder = { CRITICAL: 4, HIGH: 3, MEDIUM: 2, LOW: 1 };

export default function MyGrievances() {
  const { language, t } = useLanguage();
  const [grievances, setGrievances] = useState<CitizenGrievanceSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [sortOrder, setSortOrder] = useState<SortOrder>("LATEST");
  const [attempt, setAttempt] = useState(0);
  const loadError = t("grievancesError");

  useEffect(() => {
    let active = true;
    citizenApi.getMyGrievances({ page: 1, page_size: 100 })
      .then((response) => {
        if (active) setGrievances(response.data.items);
      })
      .catch(() => {
        if (active) setError(loadError);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [attempt, loadError]);

  const formatDate = (value: string) =>
    new Intl.DateTimeFormat(
      language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN",
      { day: "2-digit", month: "short", year: "numeric" },
    ).format(new Date(value));

  const hasActiveFilters = query.trim().length > 0 || statusFilter !== "ALL" || sortOrder !== "LATEST";

  function clearFilters() {
    setQuery("");
    setStatusFilter("ALL");
    setSortOrder("LATEST");
  }

  const filtered = useMemo(() => {
    const normalizedQuery = query.trim().toLocaleLowerCase();
    const result = grievances.filter((item) => {
      const matchesQuery =
        !normalizedQuery ||
        [item.tracking_number, item.title, item.category, item.subcategory, item.department_name]
          .some((value) => value.toLocaleLowerCase().includes(normalizedQuery));
      const matchesStatus =
        statusFilter === "ALL" ||
        (statusFilter === "SUBMITTED" &&
          ["SUBMITTED", "ASSIGNED"].includes(item.status)) ||
        (statusFilter === "IN_PROGRESS" &&
          ["IN_PROGRESS", "REOPENED"].includes(item.status)) ||
        (statusFilter === "RESOLVED" &&
          ["RESOLVED", "CLOSED"].includes(item.status)) ||
        (statusFilter === "OVERDUE" && item.is_overdue);
      return matchesQuery && matchesStatus;
    });

    return [...result].sort((a, b) => {
      if (sortOrder === "OLDEST") {
        return new Date(a.submitted_at).getTime() - new Date(b.submitted_at).getTime();
      }
      if (sortOrder === "PRIORITY") {
        return priorityOrder[b.priority] - priorityOrder[a.priority];
      }
      return new Date(b.submitted_at).getTime() - new Date(a.submitted_at).getTime();
    });
  }, [grievances, query, sortOrder, statusFilter]);

  const counts = {
    total: grievances.length,
    submitted: grievances.filter((item) =>
      ["SUBMITTED", "ASSIGNED"].includes(item.status),
    ).length,
    progress: grievances.filter((item) =>
      ["IN_PROGRESS", "REOPENED"].includes(item.status),
    ).length,
    resolved: grievances.filter((item) =>
      ["RESOLVED", "CLOSED"].includes(item.status),
    ).length,
  };

  return (
    <CitizenPageShell active="grievances">
      <section className="citizen-page__heading">
        <h1>{t("myGrievancesTitle")}</h1>
        <p>{t("myGrievancesSubtitle")}</p>
      </section>

      <section className="citizen-page__summary" aria-label={t("totalGrievances")}>
        <div className="citizen-page__stat"><span>{t("totalGrievances")}</span><strong>{counts.total}</strong></div>
        <div className="citizen-page__stat"><span>{t("submitted")}</span><strong>{counts.submitted}</strong></div>
        <div className="citizen-page__stat"><span>{t("inProgress")}</span><strong>{counts.progress}</strong></div>
        <div className="citizen-page__stat"><span>{t("resolved")}</span><strong>{counts.resolved}</strong></div>
      </section>

      <div className="citizen-page__toolbar">
        <div className="citizen-toolbar-filters">
          <label>
            <span className="sr-only">{t("searchGrievances")}</span>
            <input
              className="citizen-page__search"
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("searchGrievances")}
            />
          </label>
          <select
            className="citizen-page__select"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as StatusFilter)}
            aria-label={t("status")}
          >
            <option value="ALL">{t("allStatuses")}</option>
            <option value="SUBMITTED">{t("submitted")}</option>
            <option value="IN_PROGRESS">{t("inProgress")}</option>
            <option value="RESOLVED">{t("resolved")}</option>
            <option value="OVERDUE">{t("overdue")}</option>
          </select>
          <select
            className="citizen-page__select"
            value={sortOrder}
            onChange={(event) => setSortOrder(event.target.value as SortOrder)}
            aria-label={t("sortLatest")}
          >
            <option value="LATEST">{t("sortLatest")}</option>
            <option value="OLDEST">{t("sortOldest")}</option>
            <option value="PRIORITY">{t("sortPriority")}</option>
          </select>
          {hasActiveFilters && (
            <button
              type="button"
              className="citizen-page__button secondary"
              onClick={clearFilters}
            >
              <RotateCcw size={15} aria-hidden="true" />
              {t("clearFilters")}
            </button>
          )}
        </div>
        <Link to="/citizen/submit" className="citizen-page__button">
          <FolderOpen size={17} aria-hidden="true" />{t("submitNewGrievance")}
        </Link>
      </div>

      {loading ? (
        <StateNotice variant="loading" message={t("loadingGrievances")} />
      ) : error ? (
        <StateNotice
          variant="error"
          message={error}
          actionLabel={t("retry")}
          onAction={() => {
            setLoading(true);
            setError("");
            setAttempt((value) => value + 1);
          }}
        />
      ) : grievances.length === 0 ? (
        <StateNotice
          variant="empty"
          title={t("emptyGrievancesTitle")}
          message={t("emptyGrievancesText")}
        />
      ) : filtered.length === 0 ? (
        <StateNotice
          variant="empty"
          message={t("noMatchingGrievances")}
          actionLabel={t("clearFilters")}
          onAction={clearFilters}
        />
      ) : (
        <div className="citizen-page__table-wrap">
          <table className="citizen-page__table">
            <thead>
              <tr>
                <th>{t("reference")}</th>
                <th>{t("grievance")}</th>
                <th>{t("date")}</th>
                <th>{t("status")}</th>
                <th>{t("action")}</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((item) => (
                <tr key={item.grievance_id}>
                  <td>
                    <span className="citizen-mono">{item.tracking_number}</span>
                  </td>
                  <td>
                    <strong>{item.title}</strong>
                    <div className="citizen-table-sub">
                      {item.category} · {item.subcategory} · {item.department_name}
                    </div>
                  </td>
                  <td>{formatDate(item.submitted_at)}</td>
                  <td>
                    <div className="citizen-meta-row">
                      <StatusBadge status={item.status} overdue={item.is_overdue} />
                      <PriorityBadge priority={item.priority} />
                    </div>
                  </td>
                  <td>
                    <Link
                      to={`/citizen/grievance/${item.grievance_id}`}
                      className="citizen-page__button secondary"
                    >
                      {t("viewDetails")}<ArrowRight size={15} aria-hidden="true" />
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </CitizenPageShell>
  );
}

import { useEffect, useMemo, useState } from "react";
import { ArrowRight, FolderOpen, RotateCcw } from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import PriorityBadge from "../../components/citizen/PriorityBadge";
import StateNotice from "../../components/citizen/StateNotice";
import StatusBadge from "../../components/citizen/StatusBadge";
import {
  getAllMyGrievances,
  type CitizenGrievanceSummary,
} from "../../api/citizen";
import { useLanguage } from "../../i18n/LanguageContext";

type StatusFilter = "ALL" | "SUBMITTED" | "IN_PROGRESS" | "RESOLVED" | "OVERDUE";
type SortOrder = "LATEST" | "OLDEST" | "PRIORITY";

const priorityOrder = { CRITICAL: 4, HIGH: 3, MEDIUM: 2, LOW: 1 };
const PAGE_SIZE = 20;

function timestamp(value: string) {
  const parsed = new Date(value).getTime();
  return Number.isFinite(parsed) ? parsed : 0;
}

export default function MyGrievances() {
  const { language, t } = useLanguage();
  const [grievances, setGrievances] = useState<CitizenGrievanceSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [sortOrder, setSortOrder] = useState<SortOrder>("LATEST");
  const [currentPage, setCurrentPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const loadError = t("grievancesError");

  useEffect(() => {
    let active = true;
    getAllMyGrievances()
      .then(({ items }) => {
        if (active) setGrievances(items);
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
    Number.isFinite(new Date(value).getTime())
      ? new Intl.DateTimeFormat(
          language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN",
          { day: "2-digit", month: "short", year: "numeric" },
        ).format(new Date(value))
      : t("notAvailable");

  const hasActiveFilters = query.trim().length > 0 || statusFilter !== "ALL" || sortOrder !== "LATEST";

  function clearFilters() {
    setQuery("");
    setStatusFilter("ALL");
    setSortOrder("LATEST");
    setCurrentPage(1);
  }

  const filtered = useMemo(() => {
    const normalizedQuery = query.trim().toLocaleLowerCase();
    const result = grievances.filter((item) => {
      const matchesQuery =
        !normalizedQuery ||
        [item.tracking_number, item.title, item.category, item.subcategory, item.department_name]
          .some((value) => value?.toLocaleLowerCase().includes(normalizedQuery));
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
        return timestamp(a.submitted_at) - timestamp(b.submitted_at);
      }
      if (sortOrder === "PRIORITY") {
        return (priorityOrder[b.priority] ?? 0) - (priorityOrder[a.priority] ?? 0);
      }
      return timestamp(b.submitted_at) - timestamp(a.submitted_at);
    });
  }, [grievances, query, sortOrder, statusFilter]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const visiblePage = Math.min(currentPage, pageCount);
  const pageItems = filtered.slice(
    (visiblePage - 1) * PAGE_SIZE,
    visiblePage * PAGE_SIZE,
  );
  const firstVisibleItem = filtered.length === 0 ? 0 : (visiblePage - 1) * PAGE_SIZE + 1;
  const lastVisibleItem = Math.min(visiblePage * PAGE_SIZE, filtered.length);
  const resultsText = t("showingResults")
    .replace("{start}", String(firstVisibleItem))
    .replace("{end}", String(lastVisibleItem))
    .replace("{count}", String(filtered.length));
  const pageText = t("pageOfPages")
    .replace("{page}", String(visiblePage))
    .replace("{pages}", String(pageCount));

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
              onChange={(event) => {
                setQuery(event.target.value);
                setCurrentPage(1);
              }}
              placeholder={t("searchGrievances")}
            />
          </label>
          <select
            className="citizen-page__select"
            value={statusFilter}
            onChange={(event) => {
              setStatusFilter(event.target.value as StatusFilter);
              setCurrentPage(1);
            }}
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
            onChange={(event) => {
              setSortOrder(event.target.value as SortOrder);
              setCurrentPage(1);
            }}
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
            setGrievances([]);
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
        <>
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
                {pageItems.map((item) => (
                  <tr key={item.grievance_id}>
                    <td>
                      <span className="citizen-mono">{item.tracking_number || t("notAvailable")}</span>
                    </td>
                    <td>
                      <strong>{item.title || t("notAvailable")}</strong>
                      <div className="citizen-table-sub">
                        {item.category || t("notAvailable")} · {item.subcategory || t("notAvailable")} · {item.department_name || t("notAvailable")}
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
                        to={`/citizen/grievance/${encodeURIComponent(item.grievance_id)}`}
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
          <nav className="citizen-page__pagination" aria-label={t("grievancePagination")}>
            <span>{resultsText}</span>
            <div>
              <button
                type="button"
                className="citizen-page__button secondary"
                disabled={visiblePage <= 1}
                onClick={() => setCurrentPage(visiblePage - 1)}
              >
                {t("previousPage")}
              </button>
              <span aria-live="polite">{pageText}</span>
              <button
                type="button"
                className="citizen-page__button secondary"
                disabled={visiblePage >= pageCount}
                onClick={() => setCurrentPage(visiblePage + 1)}
              >
                {t("nextPage")}
              </button>
            </div>
          </nav>
        </>
      )}
    </CitizenPageShell>
  );
}

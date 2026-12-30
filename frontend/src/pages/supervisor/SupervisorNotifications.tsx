import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle, Bell, CheckCheck, RefreshCw,
  Inbox, CircleDot, Clock3, ShieldCheck
} from "lucide-react";
import {
  STAFF_NOTIFICATION_UNREAD_EVENT,
  staffNotificationApi,
  type StaffNotification,
  type StaffNotificationUnreadEventDetail
} from "../../api/staff-notifications";
import { supervisorApiErrorMessage } from "./supervisor-api-error";
import "./supervisor-pages.css";

export default function SupervisorNotifications() {
  const [items, setItems] = useState<StaffNotification[]>([]);
  const [unread, setUnread] = useState<number | null>(null);
  const [filter, setFilter] = useState<"all" | "unread">("all");
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [actionId, setActionId] = useState<string | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async (target = 1) => {
    setRefreshing(true);
    setError("");

    try {
      const response = await staffNotificationApi.list({
        page: target,
        page_size: 20,
        unread_only: filter === "unread"
      });

      setItems(response.items);
      setUnread(response.unread_count);
      setPage(target);
      setTotalPages(response.total_pages);

      window.dispatchEvent(
        new CustomEvent<StaffNotificationUnreadEventDetail>(
          STAFF_NOTIFICATION_UNREAD_EVENT,
          { detail: { unread_count: response.unread_count } }
        )
      );
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(caught, "Unable to load notifications.")
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [filter]);

  useEffect(() => {
    void Promise.resolve().then(() => load(1));
  }, [load]);

  async function markRead(item: StaffNotification) {
    if (item.is_read || actionId !== null) return;

    setActionId(item.id);

    try {
      await staffNotificationApi.markRead(item.id);
      await load(page);
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to mark notification as read."
        )
      );
    } finally {
      setActionId(null);
    }
  }

  async function markAll() {
    if (markingAll || !unread) return;

    setMarkingAll(true);

    try {
      await staffNotificationApi.markAllRead();
      await load(1);
    } catch (caught) {
      setError(
        supervisorApiErrorMessage(
          caught,
          "Unable to mark notifications as read."
        )
      );
    } finally {
      setMarkingAll(false);
    }
  }

  function formatDate(value: string) {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) return value;

    return new Intl.DateTimeFormat("en-IN", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: true
    }).format(date);
  }

  return (
    <main className="supervisor-page notifications-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">COMMUNICATIONS &amp; UPDATES</div>
          <h1>Notification <span>Centre</span></h1>
          <p>Stay informed about departmental operations and grievance updates.</p>
        </div>

        <div className="supervisor-header-actions">
          <button
            className="supervisor-button"
            onClick={() => void load(page)}
            disabled={refreshing}
          >
            <RefreshCw
              size={15}
              className={refreshing ? "notifications-spin" : ""}
            />
            {refreshing ? "Refreshing..." : "Refresh"}
          </button>

          <button
            className="supervisor-button primary"
            onClick={() => void markAll()}
            disabled={!unread || markingAll || loading}
          >
            <CheckCheck size={15}/>
            {markingAll ? "Updating..." : "Mark all read"}
          </button>
        </div>
      </header>

      <section className="notifications-overview">
        <div className="notifications-overview-main">
          <div className="notifications-overview-icon">
            <Bell size={23}/>
          </div>
          <div>
            <span>YOUR NOTIFICATION INBOX</span>
            <h2>
              {unread === null ? "--" : unread}
              <small> unread notifications</small>
            </h2>
            <p>Department-authorised operational communication.</p>
          </div>
        </div>

        <div className="notifications-overview-status">
          <span/>
          Inbox synchronisation
          <strong>{refreshing ? "Updating" : "Connected"}</strong>
        </div>
      </section>

      {error && (
        <div className="supervisor-alert" role="alert">
          <AlertTriangle size={18}/>
          <span>{error}</span>
          <button onClick={() => void load(page)}>Retry</button>
        </div>
      )}

      <section className="supervisor-panel notifications-inbox">

        <div className="supervisor-panel-heading notifications-panel-heading">
          <div>
            <h2>Notifications</h2>
            <p>
              {filter === "all"
                ? "All received departmental updates"
                : "Notifications awaiting your attention"}
            </p>
          </div>

          <div className="notifications-count-badge">
            <Bell size={14}/>
            {unread === null ? "--" : unread}
            <span>Unread</span>
          </div>
        </div>

        <div className="notifications-filter-bar">
          <div className="notifications-filter-tabs">
            <button
              className={filter === "all" ? "active" : ""}
              aria-pressed={filter === "all"}
              onClick={() => setFilter("all")}
            >
              <Inbox size={15}/>
              All notifications
            </button>

            <button
              className={filter === "unread" ? "active" : ""}
              aria-pressed={filter === "unread"}
              onClick={() => setFilter("unread")}
            >
              <CircleDot size={14}/>
              Unread
              {unread !== null && <span>{unread}</span>}
            </button>
          </div>

          <span className="notifications-page-indicator">
            Page {page} of {totalPages}
          </span>
        </div>

        {loading ? (
          <div className="notifications-state">
            <RefreshCw size={25} className="notifications-spin"/>
            <h3>Loading notifications</h3>
            <p>Retrieving your authorised inbox.</p>
          </div>
        ) : error && items.length === 0 ? (
          <div className="notifications-state">
            <AlertTriangle size={27}/>
            <h3>Notifications unavailable</h3>
            <p>Unable to retrieve your notification inbox.</p>
            <button
              className="supervisor-button"
              onClick={() => void load(page)}
            >
              Retry
            </button>
          </div>
        ) : items.length === 0 ? (
          <div className="notifications-state">
            <div className="notifications-empty-icon">
              <Inbox size={27}/>
            </div>
            <h3>
              {filter === "unread"
                ? "You're all caught up"
                : "No notifications yet"}
            </h3>
            <p>
              {filter === "unread"
                ? "There are no unread notifications requiring your attention."
                : "New departmental updates will appear here."}
            </p>
            {filter === "unread" && (
              <button
                className="supervisor-button"
                onClick={() => setFilter("all")}
              >
                View all notifications
              </button>
            )}
          </div>
        ) : (
          <div className="notifications-list">
            {items.map(item => (
              <article
                className={`notifications-card ${item.is_read ? "read" : "unread"}`}
                key={item.id}
              >
                <div className={`notifications-card-icon ${item.is_read ? "read" : "unread"}`}>
                  {item.is_read
                    ? <ShieldCheck size={19}/>
                    : <Bell size={19}/>}
                </div>

                <div className="notifications-card-content">
                  <div className="notifications-card-title">
                    <h3>{item.title}</h3>
                    {!item.is_read && (
                      <span className="notifications-new-badge">NEW</span>
                    )}
                  </div>

                  <p>{item.message}</p>

                  {item.grievance_reference && (
                    <span className="notifications-reference">
                      <FileReferenceIcon/>
                      {item.grievance_reference}
                    </span>
                  )}

                  <div className="notifications-card-date">
                    <Clock3 size={12}/>
                    <time dateTime={item.created_at}>
                      {formatDate(item.created_at)}
                    </time>
                  </div>
                </div>

                <div className="notifications-card-action">
                  {item.is_read ? (
                    <span className="notifications-read-label">
                      <CheckCheck size={14}/>
                      Read
                    </span>
                  ) : (
                    <button
                      className="notifications-mark-button"
                      onClick={() => void markRead(item)}
                      disabled={actionId !== null}
                    >
                      <CheckCheck size={14}/>
                      {actionId === item.id ? "Updating..." : "Mark as read"}
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}

        {totalPages > 1 && (
          <div className="notifications-pagination">
            <span>
              Page {page} of {totalPages}
            </span>

            <div>
              <button
                className="supervisor-button"
                disabled={page <= 1 || loading}
                onClick={() => void load(page - 1)}
              >
                Previous
              </button>

              <button
                className="supervisor-button"
                disabled={page >= totalPages || loading}
                onClick={() => void load(page + 1)}
              >
                Next
              </button>
            </div>
          </div>
        )}

      </section>

      <div className="notifications-governance">
        <ShieldCheck size={17}/>
        <p>
          <strong>Secure communication:</strong> Notifications are retrieved
          through your authorised account context. Read status is synchronised
          with the notification service.
        </p>
      </div>

    </main>
  );
}

function FileReferenceIcon() {
  return <Inbox size={12}/>;
}
import { useCallback, useEffect, useState } from "react";
import axios from "axios";
import {
  Bell, BellRing, ShieldCheck, Inbox, Clock3, LockKeyhole,
  CheckCheck, Check, RefreshCw, AlertCircle, ArrowUpRight
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import {
  STAFF_NOTIFICATION_UNREAD_EVENT,
  staffNotificationApi,
  type StaffNotification,
  type StaffNotificationUnreadEventDetail,
} from "../../api/staff-notifications";
import { useAuth } from "../../auth/AuthContext";
import "./notifications.css";

type Filter = "all" | "unread";

function formatNotificationDate(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";

  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function eventLabel(event: StaffNotification["event_type"]) {
  const labels: Record<StaffNotification["event_type"], string> = {
    GRIEVANCE_REGISTERED: "New grievance",
    GRIEVANCE_ASSIGNED: "Assignment",
    SLA_WARNING: "SLA warning",
    RESOLUTION_PROPOSED: "Resolution",
    GRIEVANCE_REOPENED: "Reopened",
    REMINDER: "Reminder",
    ESCALATION: "Escalation",
  };
  return labels[event];
}

export default function Notifications() {
  const navigate = useNavigate();
  const { signOut } = useAuth();
  const [items, setItems] = useState<StaffNotification[]>([]);
  const [filter, setFilter] = useState<Filter>("all");
  const [unreadCount, setUnreadCount] = useState(0);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [markingAll, setMarkingAll] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  const handleApiFailure = useCallback(async (
    caught: unknown,
    fallbackMessage: string,
  ) => {
    if (axios.isAxiosError(caught) && caught.response?.status === 401) {
      await signOut();
      navigate("/login/officer", { replace: true });
      return;
    }
    setError(fallbackMessage);
  }, [navigate, signOut]);

  const loadNotifications = useCallback(async (
    targetPage: number,
    targetFilter: Filter,
    background = false,
  ) => {
    if (background) setRefreshing(true);
    else setLoading(true);

    setError("");
    setSuccess("");

    try {
      const response = await staffNotificationApi.list({
        page: targetPage,
        page_size: 20,
        unread_only: targetFilter === "unread",
      });

      setItems(response.items);
      setUnreadCount(response.unread_count);
      setTotalPages(response.total_pages);
      setPage(targetPage);
      window.dispatchEvent(new CustomEvent<StaffNotificationUnreadEventDetail>(
        STAFF_NOTIFICATION_UNREAD_EVENT,
        { detail: { unread_count: response.unread_count } },
      ));
    } catch (caught) {
      await handleApiFailure(
        caught,
        "Unable to load notifications. Please try again.",
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [handleApiFailure]);

  useEffect(() => {
    void Promise.resolve().then(() => loadNotifications(1, filter));
  }, [filter, loadNotifications]);

  const handleMarkRead = async (notification: StaffNotification) => {
    if (notification.is_read || busyId) return;

    setBusyId(notification.id);
    setError("");
    setSuccess("");

    try {
      await staffNotificationApi.markRead(notification.id);
      await loadNotifications(page, filter, true);
      setSuccess("Notification marked as read.");
    } catch (caught) {
      await handleApiFailure(
        caught,
        "Could not update notification. Please try again.",
      );
    } finally {
      setBusyId(null);
    }
  };

  const handleMarkAllRead = async () => {
    if (unreadCount === 0 || markingAll) return;

    setMarkingAll(true);
    setError("");
    setSuccess("");

    try {
      await staffNotificationApi.markAllRead();
      await loadNotifications(1, filter, true);
      setSuccess("All notifications marked as read.");
    } catch (caught) {
      await handleApiFailure(
        caught,
        "Could not mark all notifications as read.",
      );
    } finally {
      setMarkingAll(false);
    }
  };

  const handleOpenGrievance = (notification: StaffNotification) => {
    if (!notification.grievance_id) return;

    if (!notification.is_read) {
      void handleMarkRead(notification);
    }

    navigate(`/officer/grievances/${notification.grievance_id}`);
  };

  return (
    <section className="notifications-page">
      <div className="nt-ambient nt-ambient-one" />
      <div className="nt-ambient nt-ambient-two" />

      <header className="nt-header">
        <div>
          <div className="nt-eyebrow"><span /> OFFICER WORKSPACE / COMMUNICATIONS</div>
          <h1>Notifications<span>.</span></h1>
          <p>Stay informed about important updates across your department.</p>
          <div className="nt-meta">
            <ShieldCheck size={15} />
            <span>Authorised officer workspace</span><i />
            <span>Notification centre</span>
          </div>
        </div>
        <div className="nt-header-icon">
          <BellRing size={25} />
          {unreadCount > 0 && <span />}
        </div>
      </header>

      <section className="nt-overview">
        <div className="nt-overview-icon"><Bell size={22} /></div>
        <div className="nt-overview-copy">
          <span className="nt-overview-label">NOTIFICATION CENTRE</span>
          <h2>Your updates, in one place.</h2>
          <p>Important grievance and departmental notifications, delivered to your authorised inbox.</p>
        </div>
        <div className="nt-connection">
          <span className="nt-connection-dot" />
          <span>Live notification service</span>
        </div>
      </section>

      <section className="nt-content-panel">
        <div className="nt-panel-top">
          <div>
            <span className="nt-section-kicker">YOUR INBOX</span>
            <h2>All notifications</h2>
            <p>Updates relevant to your authorised department access.</p>
          </div>
          <div className="nt-inbox-symbol"><Inbox size={21} /></div>
        </div>

        <div className="nt-filter-row">
          <div className="nt-filter-tabs">
            <button
              className={`nt-filter-tab ${filter === "all" ? "nt-filter-active" : ""}`}
              onClick={() => setFilter("all")}
              type="button"
            >
              All notifications
            </button>
            <button
              className={`nt-filter-tab ${filter === "unread" ? "nt-filter-active" : ""}`}
              onClick={() => setFilter("unread")}
              type="button"
            >
              Unread {unreadCount > 0 && <span className="nt-unread-count">{unreadCount}</span>}
            </button>
          </div>

          <div className="nt-toolbar">
            <span className="nt-count-placeholder">{unreadCount} unread</span>
            <button className="nt-icon-action" onClick={() => void loadNotifications(page, filter, true)} disabled={refreshing} title="Refresh">
              <RefreshCw size={15} className={refreshing ? "nt-spinning" : ""} />
            </button>
            <button className="nt-mark-all" onClick={() => void handleMarkAllRead()} disabled={!unreadCount || markingAll}>
              <CheckCheck size={14} />
              {markingAll ? "Updating..." : "Mark all read"}
            </button>
          </div>
        </div>

        {error && (
          <div className="nt-error">
            <AlertCircle size={16} /> {error}
          </div>
        )}
        {success && (
          <div className="nt-success">
            <CheckCheck size={16} /> {success}
          </div>
        )}

        {loading ? (
          <div className="nt-loading">
            <RefreshCw size={23} className="nt-spinning" />
            <span>Loading your notifications...</span>
          </div>
        ) : items.length === 0 ? (
          <div className="nt-empty-state">
            <div className="nt-empty-visual">
              <div className="nt-empty-ring nt-ring-one" />
              <div className="nt-empty-ring nt-ring-two" />
              <div className="nt-empty-icon"><Inbox size={34} strokeWidth={1.5} /></div>
            </div>
            <span className="nt-empty-kicker">{filter === "unread" ? "ALL CAUGHT UP" : "INBOX CLEAR"}</span>
            <h3>{filter === "unread" ? "No unread notifications." : "No notifications yet."}</h3>
            <p>
              {filter === "unread"
                ? "You have read all notifications currently available to your account."
                : "New authorised grievance and department updates will appear here."}
            </p>
            <div className="nt-empty-security">
              <LockKeyhole size={15} />
              <span>Notifications are restricted to authorised department access.</span>
            </div>
          </div>
        ) : (
          <div className="nt-list">
            {items.map((notification) => (
              <article
                key={notification.id}
                className={`nt-notification ${notification.is_read ? "nt-read" : "nt-unread"}`}
              >
                <div className="nt-notification-symbol">
                  <Bell size={18} />
                </div>
                <div className="nt-notification-body">
                  <div className="nt-notification-heading">
                    <span className="nt-event-label">{eventLabel(notification.event_type)}</span>
                    {!notification.is_read && <span className="nt-new-indicator">NEW</span>}
                  </div>
                  <h3>{notification.title}</h3>
                  <p>{notification.message}</p>
                  <div className="nt-notification-meta">
                    <span><Clock3 size={13} /> {formatNotificationDate(notification.created_at)}</span>
                    {notification.grievance_reference && (
                      <span className="nt-reference">Reference: {notification.grievance_reference}</span>
                    )}
                  </div>
                  {notification.grievance_id && (
                    <button className="nt-open-grievance" onClick={() => handleOpenGrievance(notification)}>
                      View grievance <ArrowUpRight size={14} />
                    </button>
                  )}
                </div>
                {!notification.is_read && (
                  <button
                    className="nt-read-action"
                    onClick={() => void handleMarkRead(notification)}
                    disabled={busyId === notification.id}
                    title="Mark as read"
                  >
                    <Check size={16} />
                    <span>{busyId === notification.id ? "Updating" : "Mark read"}</span>
                  </button>
                )}
              </article>
            ))}
          </div>
        )}

        {!loading && totalPages > 1 && (
          <div className="nt-pagination">
            <span>Page {page} of {totalPages}</span>
            <div>
              <button disabled={page <= 1} onClick={() => void loadNotifications(page - 1, filter)}>Previous</button>
              <button disabled={page >= totalPages} onClick={() => void loadNotifications(page + 1, filter)}>Next</button>
            </div>
          </div>
        )}

        <div className="nt-panel-footer">
          <div><ShieldCheck size={15} /><span>Nyay Saathi · Officer Communications</span></div>
          <span>Secure notification workspace</span>
        </div>
      </section>

      <footer className="nt-footer">
        <span>NYAY SAATHI · OFFICER PORTAL</span>
        <span>Official communication workspace</span>
      </footer>
    </section>
  );
}

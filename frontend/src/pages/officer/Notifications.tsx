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
import { useLanguage } from "../../i18n/LanguageContext";
import type { Language, TranslationKey } from "../../i18n/translations";
import "./notifications.css";

type Filter = "all" | "unread";

function formatNotificationDate(value: string, language: Language, unavailable: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return unavailable;

  return new Intl.DateTimeFormat(language === "hi" ? "hi-IN" : language === "mr" ? "mr-IN" : "en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function eventLabel(event: StaffNotification["event_type"], t: (key: TranslationKey) => string) {
  const keys: Record<StaffNotification["event_type"], TranslationKey> = {
    GRIEVANCE_REGISTERED: "newGrievanceNotification",
    GRIEVANCE_ASSIGNED: "assignmentNotification",
    SLA_WARNING: "slaWarningNotification",
    RESOLUTION_PROPOSED: "resolutionNotification",
    GRIEVANCE_REOPENED: "reopenedNotification",
    REMINDER: "reminderNotification",
    ESCALATION: "escalationNotification",
  };
  return t(keys[event]);
}

export default function Notifications() {
  const navigate = useNavigate();
  const { language, t } = useLanguage();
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
      try {
        await signOut();
        navigate("/login/officer", { replace: true });
      } catch {
        setError(t("signOutError"));
      }
      return;
    }
    setError(fallbackMessage);
  }, [navigate, signOut, t]);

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
        t("notificationLoadError"),
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [handleApiFailure, t]);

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
      setSuccess(t("notificationMarkedRead"));
    } catch (caught) {
      await handleApiFailure(
        caught,
        t("notificationUpdateError"),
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
      setSuccess(t("allNotificationsMarkedRead"));
    } catch (caught) {
      await handleApiFailure(
        caught,
        t("notificationMarkAllError"),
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

    navigate(`/officer/grievances/${encodeURIComponent(notification.grievance_id)}`);
  };

  return (
    <section className="notifications-page">
      <div className="nt-ambient nt-ambient-one" />
      <div className="nt-ambient nt-ambient-two" />

      <header className="nt-header">
        <div>
          <div className="nt-eyebrow"><span /> {t("officerCommunications")}</div>
          <h1>{t("notifications")}<span>.</span></h1>
          <p>{t("notificationsSubtitle")}</p>
          <div className="nt-meta">
            <ShieldCheck size={15} />
            <span>{t("authorizedOfficerWorkspace")}</span><i />
            <span>{t("notificationCenter")}</span>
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
          <span className="nt-overview-label">{t("notificationCenter")}</span>
          <h2>{t("notificationOverviewTitle")}</h2>
          <p>{t("notificationOverviewBody")}</p>
        </div>
        <div className="nt-connection">
          <span className="nt-connection-dot" />
          <span>{t("liveNotificationService")}</span>
        </div>
      </section>

      <section className="nt-content-panel">
        <div className="nt-panel-top">
          <div>
            <span className="nt-section-kicker">{t("yourInbox")}</span>
            <h2>{t("allNotifications")}</h2>
            <p>{t("notificationsAccessSubtitle")}</p>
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
              {t("allNotifications")}
            </button>
            <button
              className={`nt-filter-tab ${filter === "unread" ? "nt-filter-active" : ""}`}
              onClick={() => setFilter("unread")}
              type="button"
            >
              {t("unreadNotifications")} {unreadCount > 0 && <span className="nt-unread-count">{unreadCount}</span>}
            </button>
          </div>

          <div className="nt-toolbar">
            <span className="nt-count-placeholder">{t("unreadCountLabel").replace("{count}", String(unreadCount))}</span>
            <button className="nt-icon-action" onClick={() => void loadNotifications(page, filter, true)} disabled={refreshing} title={t("refresh")}>
              <RefreshCw size={15} className={refreshing ? "nt-spinning" : ""} />
            </button>
            <button className="nt-mark-all" onClick={() => void handleMarkAllRead()} disabled={!unreadCount || markingAll}>
              <CheckCheck size={14} />
              {markingAll ? t("updating") : t("markAllRead")}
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
            <span>{t("loadingNotifications")}</span>
          </div>
        ) : items.length === 0 ? (
          <div className="nt-empty-state">
            <div className="nt-empty-visual">
              <div className="nt-empty-ring nt-ring-one" />
              <div className="nt-empty-ring nt-ring-two" />
              <div className="nt-empty-icon"><Inbox size={34} strokeWidth={1.5} /></div>
            </div>
            <span className="nt-empty-kicker">{filter === "unread" ? t("allCaughtUp") : t("inboxClear")}</span>
            <h3>{filter === "unread" ? t("noUnreadNotifications") : t("noNotificationsYet")}</h3>
            <p>
              {filter === "unread"
                ? t("allNotificationsRead")
                : t("newNotificationsAppear")}
            </p>
            <div className="nt-empty-security">
              <LockKeyhole size={15} />
              <span>{t("notificationsRestricted")}</span>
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
                    <span className="nt-event-label">{eventLabel(notification.event_type, t)}</span>
                    {!notification.is_read && <span className="nt-new-indicator">{t("newIndicator")}</span>}
                  </div>
                  <h3>{notification.title}</h3>
                  <p>{notification.message}</p>
                  <div className="nt-notification-meta">
                    <span><Clock3 size={13} /> {formatNotificationDate(notification.created_at, language, t("notAvailable"))}</span>
                    {notification.grievance_reference && (
                      <span className="nt-reference">{t("reference")}: {notification.grievance_reference}</span>
                    )}
                  </div>
                  {notification.grievance_id && (
                    <button className="nt-open-grievance" onClick={() => handleOpenGrievance(notification)}>
                      {t("viewGrievance")} <ArrowUpRight size={14} />
                    </button>
                  )}
                </div>
                {!notification.is_read && (
                  <button
                    className="nt-read-action"
                    onClick={() => void handleMarkRead(notification)}
                    disabled={busyId === notification.id}
                    title={t("markAsRead")}
                  >
                    <Check size={16} />
                    <span>{busyId === notification.id ? t("updating") : t("markRead")}</span>
                  </button>
                )}
              </article>
            ))}
          </div>
        )}

        {!loading && totalPages > 1 && (
          <div className="nt-pagination">
            <span>{t("pageOfPages").replace("{page}", String(page)).replace("{pages}", String(totalPages))}</span>
            <div>
              <button disabled={page <= 1} onClick={() => void loadNotifications(page - 1, filter)}>{t("previousPage")}</button>
              <button disabled={page >= totalPages} onClick={() => void loadNotifications(page + 1, filter)}>{t("nextPage")}</button>
            </div>
          </div>
        )}

        <div className="nt-panel-footer">
          <div><ShieldCheck size={15} /><span>{t("officerCommunicationsFooter")}</span></div>
          <span>{t("secureNotificationWorkspace")}</span>
        </div>
      </section>

      <footer className="nt-footer">
        <span>NYAY SAATHI · OFFICER PORTAL</span>
        <span>Official communication workspace</span>
      </footer>
    </section>
  );
}

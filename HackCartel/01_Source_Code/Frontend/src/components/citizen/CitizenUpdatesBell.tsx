import { useEffect, useRef, useState } from "react";
import { ArrowRight, Bell, CheckCircle2, Clock3, FolderOpen } from "lucide-react";
import { Link } from "react-router-dom";
import { citizenApi, type CitizenGrievanceSummary } from "../../api/citizen";
import { isSupabaseConfigured } from "../../api/supabase";
import { useLanguage } from "../../i18n/LanguageContext";

type CitizenUpdatesBellProps = {
  buttonClassName?: string;
  grievances?: Array<{
    grievance_id: string;
    tracking_number?: string;
    title?: string;
    status?: string;
    submitted_at?: string;
  }>;
};

const copy = {
  en: {
    ariaLabel: "Grievance updates",
    heading: "Recent grievance updates",
    loading: "Checking your latest updates...",
    empty: "No grievance updates yet. Status changes on your complaints will appear here.",
    actionRequired: "Action needed: please confirm or dispute resolution",
    viewAll: "View all grievances",
    footerNote: "Showing live status updates from your submitted grievances.",
  },
  hi: {
    ariaLabel: "शिकायत अपडेट",
    heading: "हाल के शिकायत अपडेट",
    loading: "आपके नवीनतम अपडेट जाँचे जा रहे हैं...",
    empty: "अभी कोई शिकायत अपडेट नहीं है। आपकी शिकायतों की स्थिति यहाँ दिखाई देगी।",
    actionRequired: "कार्रवाई आवश्यक: कृपया समाधान की पुष्टि या विवाद करें",
    viewAll: "सभी शिकायतें देखें",
    footerNote: "आपकी दर्ज शिकायतों के लाइव स्थिति अपडेट दिखाए जा रहे हैं।",
  },
  mr: {
    ariaLabel: "तक्रार अपडेट्स",
    heading: "अलीकडील तक्रार अपडेट्स",
    loading: "तुमचे ताजे अपडेट्स तपासत आहोत...",
    empty: "अद्याप कोणतेही तक्रार अपडेट नाहीत. तुमच्या तक्रारींची स्थिती येथे दिसेल.",
    actionRequired: "कृती आवश्यक: कृपया निराकरणाची पुष्टी किंवा तक्रार करा",
    viewAll: "सर्व तक्रारी पहा",
    footerNote: "तुमच्या नोंदवलेल्या तक्रारींचे थेट स्थिती अपडेट्स दाखवले आहेत.",
  },
} as const;

export default function CitizenUpdatesBell({
  buttonClassName = "citizen-page__notice",
  grievances,
}: CitizenUpdatesBellProps) {
  const { language } = useLanguage();
  const labels = copy[language];
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<CitizenGrievanceSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const wrapperRef = useRef<HTMLDivElement | null>(null);

  const resolvedItems = grievances
    ? grievances.slice(0, 5)
    : items.slice(0, 5);

  const actionNeededCount = resolvedItems.filter(
    (g) => g.status === "RESOLVED",
  ).length;

  useEffect(() => {
    if (!open) return;
    function handleOutsideClick(event: MouseEvent) {
      if (
        wrapperRef.current &&
        !wrapperRef.current.contains(event.target as Node)
      ) {
        setOpen(false);
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  function handleToggle() {
    const nextOpen = !open;
    setOpen(nextOpen);
    if (nextOpen && !grievances && isSupabaseConfigured()) {
      setLoading(true);
      void citizenApi
        .getMyGrievances({ page: 1, page_size: 5 })
        .then((res) => setItems(res.data.items))
        .catch(() => setItems([]))
        .finally(() => setLoading(false));
    }
  }

  return (
    <div ref={wrapperRef} style={{ position: "relative" }}>
      <button
        type="button"
        className={buttonClassName}
        aria-label={labels.ariaLabel}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={labels.heading}
        onClick={handleToggle}
        style={{ cursor: "pointer", position: "relative" }}
      >
        <Bell size={17} />
        {actionNeededCount > 0 && (
          <span
            aria-label={`${actionNeededCount} updates needing attention`}
            style={{
              position: "absolute",
              top: 5,
              right: 5,
              width: 8,
              height: 8,
              borderRadius: "50%",
              background: "#dc2626",
              border: "1.5px solid #fff",
            }}
          />
        )}
      </button>

      {open && (
        <div
          role="dialog"
          aria-label={labels.heading}
          style={{
            position: "absolute",
            top: "calc(100% + 10px)",
            right: 0,
            width: "min(360px, 90vw)",
            background: "#fff",
            border: "1px solid #d4deea",
            borderRadius: 12,
            boxShadow: "0 14px 34px rgba(16, 39, 71, 0.16)",
            zIndex: 60,
            overflow: "hidden",
          }}
        >
          <div
            style={{
              padding: "13px 16px",
              borderBottom: "1px solid #e6edf5",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              background: "#f8fbff",
            }}
          >
            <strong style={{ fontSize: 13, color: "#102747" }}>
              {labels.heading}
            </strong>
            <Link
              to="/citizen/grievances"
              onClick={() => setOpen(false)}
              style={{
                fontSize: 12,
                fontWeight: 700,
                color: "#1244c4",
                textDecoration: "none",
                display: "inline-flex",
                alignItems: "center",
                gap: 4,
              }}
            >
              {labels.viewAll} <ArrowRight size={13} />
            </Link>
          </div>

          <div style={{ maxHeight: 310, overflowY: "auto" }}>
            {loading ? (
              <p style={{ padding: 18, margin: 0, fontSize: 13, color: "#64748b" }}>
                {labels.loading}
              </p>
            ) : resolvedItems.length === 0 ? (
              <div
                style={{
                  padding: "22px 18px",
                  textAlign: "center",
                  color: "#64748b",
                  fontSize: 13,
                }}
              >
                <FolderOpen
                  size={22}
                  style={{ marginBottom: 8, color: "#94a3b8" }}
                />
                <p style={{ margin: 0, lineHeight: 1.5 }}>{labels.empty}</p>
              </div>
            ) : (
              resolvedItems.map((item) => {
                const isResolved = item.status === "RESOLVED";
                const isClosed = item.status === "CLOSED";
                return (
                  <Link
                    key={item.grievance_id}
                    to={`/citizen/grievance/${item.grievance_id}`}
                    onClick={() => setOpen(false)}
                    style={{
                      display: "flex",
                      alignItems: "flex-start",
                      gap: 10,
                      padding: "12px 16px",
                      borderBottom: "1px solid #eef2f7",
                      textDecoration: "none",
                      color: "#172b45",
                      background: isResolved ? "#f0fdf4" : "#fff",
                    }}
                  >
                    <span
                      style={{
                        width: 30,
                        height: 30,
                        borderRadius: 8,
                        flexShrink: 0,
                        display: "grid",
                        placeItems: "center",
                        background:
                          isResolved || isClosed ? "#dcfce7" : "#eff4ff",
                        color:
                          isResolved || isClosed ? "#15803d" : "#1244c4",
                      }}
                    >
                      {isResolved || isClosed ? (
                        <CheckCircle2 size={15} />
                      ) : (
                        <Clock3 size={15} />
                      )}
                    </span>
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div
                        style={{
                          fontSize: 13,
                          fontWeight: 700,
                          color: "#102747",
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                      >
                        {item.title || item.tracking_number || "Grievance"}
                      </div>
                      <div
                        style={{
                          fontSize: 11,
                          color: "#52657a",
                          marginTop: 3,
                        }}
                      >
                        {item.tracking_number || "—"} •{" "}
                        <strong>
                          {(item.status || "SUBMITTED").replaceAll("_", " ")}
                        </strong>
                      </div>
                      {isResolved && (
                        <div
                          style={{
                            fontSize: 11,
                            fontWeight: 700,
                            color: "#15803d",
                            marginTop: 4,
                          }}
                        >
                          {labels.actionRequired}
                        </div>
                      )}
                    </div>
                  </Link>
                );
              })
            )}
          </div>

          <div
            style={{
              padding: "9px 16px",
              fontSize: 11,
              color: "#64748b",
              background: "#f8fafc",
              borderTop: "1px solid #eef2f7",
            }}
          >
            {labels.footerNote}
          </div>
        </div>
      )}
    </div>
  );
}

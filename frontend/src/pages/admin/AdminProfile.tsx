import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Save } from "lucide-react";
import { adminApi, extractAdminApiError } from "../../api/admin";
import { useAuth } from "../../auth/AuthContext";
import "./admin-pages.css";

export default function AdminProfile() {
  const { user, refreshUser } = useAuth();
  const [displayName, setDisplayName] = useState(user?.display_name ?? "");
  const [preferredLanguage, setPreferredLanguage] = useState<"en" | "hi" | "mr">(
    user?.preferred_language ?? "en",
  );
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const saveMutation = useMutation({
    mutationFn: () =>
      adminApi.updateMyProfile({
        display_name: displayName.trim(),
        preferred_language: preferredLanguage,
      }),
    onSuccess: async () => {
      await refreshUser();
      setNotice({ tone: "success", text: "Administrator profile updated." });
    },
    onError: (err) => setNotice({ tone: "error", text: extractAdminApiError(err).message }),
  });

  return (
    <div className="admin-page">
      <div className="admin-page-header">
        <div>
          <div className="admin-eyebrow">SYSTEM ACCOUNT</div>
          <h1>My Profile</h1>
          <p>Review your verified administrator identity and update display preferences.</p>
        </div>
      </div>

      {notice && (
        <div className={`admin-alert ${notice.tone}`} role="alert">
          <span>{notice.text}</span>
          <button type="button" className="admin-btn compact" onClick={() => setNotice(null)}>Dismiss</button>
        </div>
      )}

      <section className="admin-card" style={{ maxWidth: 680 }}>
        <div className="admin-card-header"><h2>Account Details</h2></div>
        <div className="admin-card-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div className="admin-detail-grid">
            <div className="admin-detail-item">
              <span>Account UUID</span>
              <strong className="admin-mono">{user?.user_id || "—"}</strong>
            </div>
            <div className="admin-detail-item">
              <span>Verified Role</span>
              <strong><span className="admin-badge purple">{user?.platform_role}</span></strong>
            </div>
          </div>

          <div className="admin-field">
            <label htmlFor="admin-display-name">Display Name</label>
            <input
              id="admin-display-name"
              className="admin-input"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </div>

          <div className="admin-field">
            <label htmlFor="admin-pref-lang">Preferred Language</label>
            <select
              id="admin-pref-lang"
              className="admin-select"
              value={preferredLanguage}
              onChange={(e) => setPreferredLanguage(e.target.value as "en" | "hi" | "mr")}
            >
              <option value="en">English</option>
              <option value="hi">Hindi</option>
              <option value="mr">Marathi</option>
            </select>
          </div>

          <div>
            <button
              type="button"
              className="admin-btn teal"
              disabled={!displayName.trim() || saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              <Save size={14} /> {saveMutation.isPending ? "Saving..." : "Save Changes"}
            </button>
          </div>
        </div>
      </section>
    </div>
  );
}

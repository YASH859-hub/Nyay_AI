import {
  useMemo,
} from "react";
import {
  ShieldCheck,
  Building2,
  MapPin,
  Languages,
  LockKeyhole,
  CheckCircle2,
  BriefcaseBusiness,
  Fingerprint,
  Activity,
  ShieldAlert,
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import "./my-profile.css";

const languageNames: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  mr: "Marathi",
};

export default function MyProfile() {
  const { user, session } = useAuth();

  const officerName = user?.display_name?.trim() || "Department Officer";

  const initials = useMemo(() => {
    const parts = officerName.split(/\s+/).filter(Boolean);
    return parts.slice(0, 2).map((part) => part[0].toUpperCase()).join("") || "OF";
  }, [officerName]);

  const language = user?.preferred_language || "en";
  const departments = user?.department_memberships || [];
  const isActive = Boolean(user?.is_active);
  const isSessionActive = Boolean(session);

  return (
    <main className="mp-page">
      <div className="mp-ambient mp-ambient-top" />
      <div className="mp-ambient mp-ambient-bottom" />

      {/* PAGE HEADER */}
      <header className="mp-heading">
        <div>
          <div className="mp-eyebrow">
            <span />
            OFFICER WORKSPACE / ACCOUNT
          </div>

          <h1>My <span>Profile</span></h1>

          <p>
            Your professional identity, department access and account information.
          </p>

          <div className="mp-heading-meta">
            <ShieldCheck size={15} />
            <span>Authorised officer account</span>
            <i />
            <span>Official portal workspace</span>
          </div>
        </div>

        <div className="mp-secure-badge">
          <ShieldCheck size={17} />
          <span>Secure account</span>
        </div>
      </header>

      {/* IDENTITY CARD */}
      <section className="mp-identity-card">
        <div className="mp-identity-decoration" />

        <div className="mp-avatar">
          <span>{initials}</span>
          <div className="mp-avatar-status" />
        </div>

        <div className="mp-identity-content">
          <div className="mp-identity-name-row">
            <h2>{officerName}</h2>
            <span className={`mp-status ${isActive ? "mp-status-active" : "mp-status-inactive"}`}>
              <span />
              {isActive ? "Active account" : "Inactive account"}
            </span>
          </div>

          <p className="mp-identity-role">
            <BriefcaseBusiness size={15} />
            Department Officer
          </p>

          <div className="mp-identity-details">
            <span>
              <Building2 size={15} />
              Staff account
            </span>
            {user?.taluka_name && (
              <span>
                <MapPin size={15} />
                {user.taluka_name}
              </span>
            )}
            <span>
              <ShieldCheck size={15} />
              {departments.length} authorised {departments.length === 1 ? "membership" : "memberships"}
            </span>
          </div>
        </div>

        <div className="mp-identity-mark">
          <ShieldCheck size={27} />
          <span>NYAY SAATHI</span>
          <small>OFFICER PORTAL</small>
        </div>
      </section>

      {/* ACCOUNT SUMMARY */}
      <section className="mp-summary-grid">
        <article className="mp-summary-card mp-summary-blue">
          <div className="mp-summary-icon"><Fingerprint size={20} /></div>
          <div>
            <span>Platform role</span>
            <strong>{user?.platform_role || "Unavailable"}</strong>
            <small>Verified account classification</small>
          </div>
        </article>

        <article className="mp-summary-card mp-summary-teal">
          <div className="mp-summary-icon"><Building2 size={20} /></div>
          <div>
            <span>Department access</span>
            <strong>{departments.length}</strong>
            <small>Authorised memberships</small>
          </div>
        </article>

        <article className="mp-summary-card mp-summary-green">
          <div className="mp-summary-icon"><CheckCircle2 size={20} /></div>
          <div>
            <span>Account status</span>
            <strong>{isActive ? "Active" : "Inactive"}</strong>
            <small>Current account state</small>
          </div>
        </article>

        <article className="mp-summary-card mp-summary-purple">
          <div className="mp-summary-icon"><Languages size={20} /></div>
          <div>
            <span>Language</span>
            <strong>{languageNames[language] || language}</strong>
            <small>Current preference</small>
          </div>
        </article>
      </section>

      {/* MAIN INFORMATION */}
      <div className="mp-content-grid">

        {/* PROFESSIONAL INFORMATION */}
        <section className="mp-panel mp-professional-panel">
          <div className="mp-panel-heading">
            <div className="mp-panel-heading-icon">
              <BriefcaseBusiness size={19} />
            </div>

            <div>
              <h3>Professional Information</h3>
              <p>Official account information available in the system.</p>
            </div>

            <span className="mp-panel-tag">ACCOUNT RECORD</span>
          </div>

          <div className="mp-info-grid">
            <div className="mp-info-item mp-info-wide">
              <span>Full name</span>
              <strong>{officerName}</strong>
            </div>

            <div className="mp-info-item">
              <span>Designation</span>
              <strong>Department Officer</strong>
            </div>

            <div className="mp-info-item">
              <span>Platform role</span>
              <strong>{user?.platform_role || "Unavailable"}</strong>
            </div>

            <div className="mp-info-item">
              <span>Registered taluka</span>
              <strong>{user?.taluka_name || "Not specified"}</strong>
            </div>

            <div className="mp-info-item">
              <span>Preferred language</span>
              <strong>{languageNames[language] || language}</strong>
            </div>
          </div>

          <div className="mp-information-note">
            <ShieldCheck size={16} />
            <span>
              Profile information is displayed from the authenticated account record.
              Contact and employment details not supplied by the system are not displayed.
            </span>
          </div>
        </section>

        {/* DEPARTMENT ACCESS */}
        <section className="mp-panel mp-department-panel">
          <div className="mp-panel-heading">
            <div className="mp-panel-heading-icon mp-heading-teal">
              <Building2 size={19} />
            </div>

            <div>
              <h3>Department Access</h3>
              <p>Your authorised department memberships.</p>
            </div>
          </div>

          <div className="mp-access-overview">
            <div className="mp-access-count">
              <strong>{departments.length}</strong>
              <span>Authorised memberships</span>
            </div>

            <div className="mp-access-shield">
              <ShieldCheck size={23} />
            </div>
          </div>

          {departments.length > 0 ? (
            <div className="mp-membership-list">
              {departments.map((membership, index) => (
                <div className="mp-membership-item" key={`${membership.department_id}-${index}`}>
                  <div className="mp-membership-icon">
                    <Building2 size={17} />
                  </div>

                  <div className="mp-membership-copy">
                    <strong>Department membership {index + 1}</strong>
                    <span>{membership.department_role === "OFFICER" ? "Department Officer" : "Department Supervisor"}</span>
                  </div>

                  <span className="mp-membership-active">
                    <CheckCircle2 size={13} />
                    Authorised
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <div className="mp-empty-access">
              <Building2 size={23} />
              <strong>No department memberships</strong>
              <span>No authorised department memberships are available.</span>
            </div>
          )}

          <div className="mp-access-note">
            Department access is governed by the account's authorised memberships.
          </div>
        </section>

        {/* ACCOUNT PREFERENCES */}
        <section className="mp-panel">
          <div className="mp-panel-heading">
            <div className="mp-panel-heading-icon mp-heading-purple">
              <Languages size={19} />
            </div>

            <div>
              <h3>Account Preferences</h3>
              <p>Current account-level preferences.</p>
            </div>
          </div>

          <div className="mp-preference-card">
            <div className="mp-preference-icon">
              <Languages size={18} />
            </div>

            <div>
              <strong>Language preference</strong>
              <span>Selected language for your account</span>
            </div>

            <span className="mp-preference-value">
              {languageNames[language] || language}
            </span>
          </div>

          <div className="mp-preference-note">
            <Activity size={16} />
            <span>
              Language preference is read from your authenticated profile.
              Preference editing will be enabled when the supported update flow is available.
            </span>
          </div>
        </section>

        {/* SECURITY */}
        <section className="mp-panel mp-security-panel">
          <div className="mp-panel-heading">
            <div className="mp-panel-heading-icon mp-heading-green">
              <LockKeyhole size={19} />
            </div>

            <div>
              <h3>Security & Account</h3>
              <p>Current authentication and account state.</p>
            </div>

            <span className="mp-security-label">SECURITY</span>
          </div>

          <div className="mp-security-row">
            <div className="mp-security-icon">
              <ShieldCheck size={18} />
            </div>

            <div>
              <strong>Account verification</strong>
              <span>{isActive ? "Account is marked active by the system." : "Account is currently inactive."}</span>
            </div>

            <span className={isActive ? "mp-security-check" : "mp-security-warning"}>
              {isActive ? <CheckCircle2 size={17} /> : <ShieldAlert size={17} />}
            </span>
          </div>

          <div className="mp-security-row">
            <div className="mp-security-icon">
              <LockKeyhole size={18} />
            </div>

            <div>
              <strong>Authentication session</strong>
              <span>{isSessionActive ? "An authenticated session is currently present." : "No active authentication session detected."}</span>
            </div>

            <span className={isSessionActive ? "mp-security-check" : "mp-security-warning"}>
              {isSessionActive ? <CheckCircle2 size={17} /> : <ShieldAlert size={17} />}
            </span>
          </div>

          <div className="mp-security-disclaimer">
            <LockKeyhole size={15} />
            <span>
              Password changes and credential management are handled through the
              authentication provider. No unsupported security actions are exposed here.
            </span>
          </div>
        </section>
      </div>

      {/* FOOTER */}
      <footer className="mp-footer">
        <div>
          <ShieldCheck size={15} />
          <span>Nyay Saathi · Officer Account Center</span>
        </div>

        <span>Authorised access only · Account information</span>
      </footer>
    </main>
  );
}



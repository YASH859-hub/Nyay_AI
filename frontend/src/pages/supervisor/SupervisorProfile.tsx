import { useMemo } from "react";
import {
  Building2, Languages, ShieldCheck, UserRound,
  LockKeyhole, BadgeCheck, Activity, BriefcaseBusiness
} from "lucide-react";
import { useAuth } from "../../auth/AuthContext";
import "./supervisor-pages.css";

const languageNames: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  mr: "Marathi"
};

export default function SupervisorProfile() {
  const { user, session } = useAuth();

  const name = user?.display_name?.trim() || "Department Supervisor";

  const initials = useMemo(
    () => name.split(/\s+/).slice(0, 2)
      .map(part => part[0]?.toUpperCase()).join("") || "SP",
    [name]
  );

  const memberships = user?.department_memberships
    .filter(item => item.department_role === "SUPERVISOR") || [];

  const language = languageNames[user?.preferred_language || "en"]
    || user?.preferred_language || "English";

  return (
    <main className="supervisor-page profile-page">

      <header className="supervisor-page-header">
        <div>
          <div className="supervisor-eyebrow">ACCOUNT &amp; ACCESS</div>
          <h1>My <span>Profile</span></h1>
          <p>Manage and review your authenticated supervisor identity and access.</p>
        </div>

        <div className="profile-secure-label">
          <ShieldCheck size={16}/>
          Verified account context
        </div>
      </header>

      <section className="profile-hero">
        <div className="profile-hero-main">
          <div className="profile-avatar-large">{initials}</div>

          <div className="profile-identity">
            <span className="profile-identity-label">SUPERVISOR ACCOUNT</span>
            <h2>{name}</h2>
            <p><BriefcaseBusiness size={14}/> Department Supervisor</p>

            <div className="profile-identity-badges">
              <span className={user?.is_active ? "profile-active" : "profile-inactive"}>
                <span/>
                {user?.is_active ? "Active account" : "Inactive account"}
              </span>
              <span><BadgeCheck size={13}/> Authenticated identity</span>
            </div>
          </div>
        </div>

        <div className="profile-hero-side">
          <span>AUTHORISED DEPARTMENTS</span>
          <strong>{memberships.length}</strong>
          <small>Supervisor memberships</small>
        </div>
      </section>

      <section className="profile-content-grid">

        <article className="supervisor-panel profile-information-panel">
          <div className="supervisor-panel-heading">
            <div>
              <h2>Professional information</h2>
              <p>Identity details from your authenticated account</p>
            </div>
            <UserRound size={19}/>
          </div>

          <div className="profile-information-grid">
            <div className="profile-information-item">
              <span>Full name</span>
              <strong>{name}</strong>
            </div>

            <div className="profile-information-item">
              <span>Platform role</span>
              <strong>{user?.platform_role || "Unavailable"}</strong>
            </div>

            <div className="profile-information-item">
              <span><Languages size={14}/> Preferred language</span>
              <strong>{language}</strong>
            </div>

            <div className="profile-information-item">
              <span><Building2 size={14}/> Supervisor memberships</span>
              <strong>{memberships.length}</strong>
            </div>
          </div>
        </article>

        <article className="supervisor-panel profile-security-panel">
          <div className="supervisor-panel-heading">
            <div>
              <h2>Account &amp; security</h2>
              <p>Current authentication context</p>
            </div>
            <LockKeyhole size={19}/>
          </div>

          <div className="profile-security-list">
            <div className="profile-security-item">
              <div className="profile-security-icon green"><ShieldCheck size={17}/></div>
              <div>
                <strong>Account status</strong>
                <small>{user?.is_active ? "Active" : "Inactive"}</small>
              </div>
              <span className="profile-security-value">Current</span>
            </div>

            <div className="profile-security-item">
              <div className="profile-security-icon blue"><Activity size={17}/></div>
              <div>
                <strong>Authentication session</strong>
                <small>{session ? "Session available" : "Session unavailable"}</small>
              </div>
              <span className="profile-security-value">{session ? "Active" : "Unavailable"}</span>
            </div>

            <div className="profile-security-item">
              <div className="profile-security-icon purple"><Languages size={17}/></div>
              <div>
                <strong>Interface language</strong>
                <small>Current preference</small>
              </div>
              <span className="profile-security-value">{language}</span>
            </div>
          </div>
        </article>

      </section>

      <section className="supervisor-panel profile-membership-panel">
        <div className="supervisor-panel-heading">
          <div>
            <h2>Department access</h2>
            <p>Supervisor memberships associated with this account</p>
          </div>
          <Building2 size={19}/>
        </div>

        {memberships.length ? (
          <div className="profile-membership-list">
            {memberships.map((membership, index) => (
              <div className="profile-membership-item" key={`${membership.department_role}-${index}`}>
                <div className="profile-membership-icon">
                  <Building2 size={19}/>
                </div>

                <div className="profile-membership-details">
                  <strong>{membership.department_id}</strong>
                  <small>Department membership</small>
                </div>

                <span className="profile-membership-role">
                  {membership.department_role}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="supervisor-empty">
            <Building2 size={25}/>
            <h3>No supervisor memberships</h3>
            <p>No authorised supervisor department membership is available.</p>
          </div>
        )}
      </section>

      <div className="profile-governance-note">
        <ShieldCheck size={17}/>
        <p>
          <strong>Access and privacy:</strong> Information displayed here
          comes from your authenticated account context. This page does not
          expose credentials, private authentication tokens or other
          restricted account information.
        </p>
      </div>

    </main>
  );
}
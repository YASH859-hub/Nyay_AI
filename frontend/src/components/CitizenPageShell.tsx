import { useEffect, useState, type ReactNode } from "react";
import {
  CircleHelp,
  FilePlus2,
  FolderOpen,
  LayoutDashboard,
  LogOut,
  MapPin,
  Search,
  ShieldCheck,
  UserRound,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { citizenApi, type CitizenProfile } from "../api/citizen";
import { isSupabaseConfigured } from "../api/supabase";
import { useAuth } from "../auth/AuthContext";
import CitizenUpdatesBell from "./citizen/CitizenUpdatesBell";
import { useLanguage } from "../i18n/LanguageContext";
import LanguageSwitcher from "../i18n/LanguageSwitcher";
import StateNotice from "./citizen/StateNotice";
import "../citizen-pages.css";

type CitizenPageShellProps = {
  active: "dashboard" | "submit" | "track" | "grievances" | "profile" | "help";
  children: ReactNode;
};

export default function CitizenPageShell({
  active,
  children,
}: CitizenPageShellProps) {
  const navigate = useNavigate();
  const { user, signOut } = useAuth();
  const { t } = useLanguage();
  const [profile, setProfile] = useState<CitizenProfile | null>(null);
  const [profileError, setProfileError] = useState(false);
  const [profileAttempt, setProfileAttempt] = useState(0);
  const [logoutError, setLogoutError] = useState("");

  useEffect(() => {
    if (!isSupabaseConfigured()) return;
    let activeRequest = true;
    citizenApi.getProfile()
      .then((response) => {
        if (activeRequest) {
          setProfile(response.data);
          setProfileError(false);
        }
      })
      .catch(() => {
        if (activeRequest) {
          setProfile(null);
          setProfileError(true);
        }
      });
    return () => {
      activeRequest = false;
    };
  }, [profileAttempt]);

  async function logout() {
    setLogoutError("");
    try {
      await signOut();
      navigate("/login/citizen", { replace: true });
    } catch {
      setLogoutError(t("signOutError"));
    }
  }

  const displayName =
    user?.display_name?.trim() || profile?.display_name?.trim() || t("citizenAccount");
  const talukaName = user?.taluka_name?.trim() || profile?.taluka_name?.trim();
  const location = talukaName
    ? `${t("citizenPageDistrict")} · ${talukaName}`
    : t("citizenPageDistrict");

  const nav = [
    { key: "dashboard", path: "/citizen/dashboard", label: t("dashboard"), icon: LayoutDashboard },
    { key: "submit", path: "/citizen/submit", label: t("submitGrievance"), icon: FilePlus2 },
    { key: "track", path: "/citizen/track", label: t("trackGrievance"), icon: Search },
    { key: "grievances", path: "/citizen/grievances", label: t("myGrievances"), icon: FolderOpen },
    { key: "profile", path: "/citizen/profile", label: t("profile"), icon: UserRound },
    { key: "help", path: "/citizen/help", label: t("help"), icon: CircleHelp },
  ] as const;

  return (
    <div className="citizen-page">
      <div className="citizen-page__tricolor" aria-hidden="true">
        <span /><span /><span />
      </div>
      <header className="citizen-page__header">
        <div className="citizen-page__header-inner">
          <Link to="/citizen/dashboard" className="citizen-page__brand">
            <span className="citizen-page__brand-icon"><ShieldCheck size={25} /></span>
            <span>
              <strong>Nyay Saathi</strong>
              <small>{t("citizenPagePortal")}</small>
            </span>
          </Link>

          <div className="citizen-page__tools">
            <span className="citizen-page__location"><MapPin size={15} />{location}</span>
            <LanguageSwitcher />
            <CitizenUpdatesBell buttonClassName="citizen-page__notice" />
            <Link to="/citizen/profile" className="citizen-page__profile" style={{ textDecoration: "none", color: "inherit" }}>
              <span className="citizen-page__avatar">{displayName.charAt(0).toLocaleUpperCase()}</span>
              <span>
                <strong>{displayName}</strong>
                <small>{t("citizenPageVerified")}</small>
              </span>
            </Link>
          </div>
        </div>

        <nav className="citizen-page__nav" aria-label={t("primaryNavigation")}>
          <div className="citizen-page__nav-inner">
            {nav.map((item) => {
              const Icon = item.icon;
              return (
                <Link
                  key={item.key}
                  to={item.path}
                  className={active === item.key ? "is-active" : ""}
                  aria-current={active === item.key ? "page" : undefined}
                >
                  <Icon size={16} />{item.label}
                </Link>
              );
            })}
            <button type="button" onClick={logout} aria-label={t("signOut")}>
              <LogOut size={16} aria-hidden="true" />{t("signOut")}
            </button>
          </div>
        </nav>
      </header>

      <main className="citizen-page__main">
        {profileError && (
          <StateNotice
            variant="error"
            message={t("profileLoadError")}
            actionLabel={t("retry")}
            onAction={() => setProfileAttempt((value) => value + 1)}
          />
        )}
        {logoutError && <StateNotice variant="error" message={logoutError} />}
        {children}
      </main>
      <footer className="citizen-page__footer">
        <span>Nyay Saathi · {t("citizenPagePortal")}</span>
        <span>{t("citizenPageDistrict")}</span>
      </footer>
    </div>
  );
}

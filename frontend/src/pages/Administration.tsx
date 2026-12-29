import { ArrowLeft, FileText, LockKeyhole, ShieldCheck, Users } from "lucide-react";
import { Link } from "react-router-dom";
import { useLanguage } from "../i18n/LanguageContext";
import PublicHeader from "../components/PublicHeader";
import PortalCard from "../components/PortalCard";

export default function Administration() {
  const { t } = useLanguage();

  return (
    <main className="administration-page">
      <PublicHeader variant="landing" />

      <section className="administration-hero">
        <span className="section-kicker">NYAY SAATHI | {t("administration")}</span>
        <h1>{t("administration")}</h1>
        <p>{t("governmentPlatform")}</p>
        <div className="administration-grid">
          <PortalCard
            role="officer"
            title={t("officerPortal")}
            tag={t("officerTag")}
            description={t("officerLandingDescription")}
            loginLabel={t("officerLogin")}
            path="/login/officer"
            icon={<FileText size={22} />}
          />
          <PortalCard
            role="supervisor"
            title={t("supervisorPortal")}
            tag={t("supervisorTag")}
            description={t("supervisorLandingDescription")}
            loginLabel={t("supervisorLogin")}
            path="/login/supervisor"
            icon={<Users size={22} />}
          />
          <PortalCard
            role="admin"
            title={t("adminPortal")}
            tag={t("adminTag")}
            description={t("adminLandingDescription")}
            loginLabel={t("adminLogin")}
            path="/login/admin"
            icon={<LockKeyhole size={22} />}
          />
        </div>
        <Link to="/" className="administration-back">
          <ArrowLeft size={16} />{t("backHome")}
        </Link>
      </section>

      <footer className="site-footer">
        <div className="footer-brand"><ShieldCheck size={21} />NYAY SAATHI</div>
        <span>{t("footer")}</span>
      </footer>
    </main>
  );
}

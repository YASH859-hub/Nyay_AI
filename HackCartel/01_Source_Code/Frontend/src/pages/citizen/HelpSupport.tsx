import {
  ArrowLeft,
  CircleHelp,
  FilePlus2,
  Search,
  Sparkles,
} from "lucide-react";
import { Link } from "react-router-dom";
import CitizenPageShell from "../../components/CitizenPageShell";
import StateNotice from "../../components/citizen/StateNotice";
import { useLanguage } from "../../i18n/LanguageContext";

export default function HelpSupport() {
  const { t } = useLanguage();

  const faqs = [
    { q: t("helpFaq1Q"), a: t("helpFaq1A") },
    { q: t("helpFaq2Q"), a: t("helpFaq2A") },
    { q: t("helpFaq3Q"), a: t("helpFaq3A") },
    { q: t("helpFaq4Q"), a: t("helpFaq4A") },
  ];

  return (
    <CitizenPageShell active="help">
      <Link to="/citizen/dashboard" className="citizen-page__back">
        <ArrowLeft size={16} aria-hidden="true" />
        {t("backToDashboard")}
      </Link>

      <section className="citizen-page__heading">
        <h1>{t("helpTitle")}</h1>
        <p>{t("helpSubtitle")}</p>
      </section>

      <section className="citizen-help-grid" aria-label={t("helpTitle")}>
        <article className="citizen-help-card">
          <span className="citizen-help-card__icon" aria-hidden="true">
            <FilePlus2 size={20} />
          </span>
          <h2>{t("helpHowSubmitTitle")}</h2>
          <p>{t("helpHowSubmitBody")}</p>
        </article>

        <article className="citizen-help-card">
          <span className="citizen-help-card__icon" aria-hidden="true">
            <Sparkles size={20} />
          </span>
          <h2>{t("helpAiTitle")}</h2>
          <p>{t("helpAiBody")}</p>
        </article>

        <article className="citizen-help-card">
          <span className="citizen-help-card__icon" aria-hidden="true">
            <Search size={20} />
          </span>
          <h2>{t("helpTrackTitle")}</h2>
          <p>{t("helpTrackBody")}</p>
        </article>
      </section>

      <section className="citizen-page__card citizen-section-gap">
        <h2 className="citizen-section-title">
          <CircleHelp
            size={18}
            aria-hidden="true"
            style={{ verticalAlign: "text-bottom", marginRight: 8 }}
          />
          {t("helpFaqTitle")}
        </h2>
        <div className="citizen-faq-list">
          {faqs.map((item) => (
            <details key={item.q} className="citizen-faq-item">
              <summary>{item.q}</summary>
              <p>{item.a}</p>
            </details>
          ))}
        </div>
      </section>

      <div className="citizen-section-gap">
        <StateNotice
          variant="info"
          title={t("helpSupportTitle")}
          message={t("helpSupportBody")}
        />
      </div>
    </CitizenPageShell>
  );
}

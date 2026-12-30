import { useState } from "react";
import { ArrowLeft, Menu, ShieldCheck, X } from "lucide-react";
import { Link } from "react-router-dom";
import { useLanguage } from "../i18n/LanguageContext";
import LanguageSwitcher from "../i18n/LanguageSwitcher";

type PublicHeaderProps = {
  variant?: "landing" | "compact";
  backHref?: string;
};

export default function PublicHeader({
  variant = "landing",
  backHref = "/",
}: PublicHeaderProps) {
  const { t } = useLanguage();
  const [menuOpen, setMenuOpen] = useState(false);

  return (
    <header className={`public-header public-header--${variant}`}>
      <Link to="/" className="public-header__brand">
        <span className="public-header__mark" aria-hidden="true">
          <ShieldCheck size={22} />
        </span>
        <span>
          <strong>NYAY SAATHI</strong>
          <small>{t("publicBrandSubtitle")}</small>
        </span>
      </Link>

      {variant === "landing" ? (
        <>
          <button
            type="button"
            className="public-header__menu"
            onClick={() => setMenuOpen((open) => !open)}
            aria-label={t("toggleNavigation")}
            aria-expanded={menuOpen}
            aria-controls="public-primary-navigation"
          >
            {menuOpen ? <X size={22} /> : <Menu size={22} />}
          </button>
          <nav
            id="public-primary-navigation"
            className={`public-header__nav ${menuOpen ? "is-open" : ""}`}
            aria-label={t("primaryNavigation")}
          >
            <Link to="/#home" onClick={() => setMenuOpen(false)}>{t("home")}</Link>
            <Link to="/#about" onClick={() => setMenuOpen(false)}>{t("about")}</Link>
            <Link to="/#how" onClick={() => setMenuOpen(false)}>{t("howItWorks")}</Link>
            <Link to="/administration" onClick={() => setMenuOpen(false)}>
              {t("administration")}
            </Link>
            <Link to="/#contact" onClick={() => setMenuOpen(false)}>{t("contact")}</Link>
            <LanguageSwitcher />
          </nav>
        </>
      ) : (
        <div className="public-header__actions">
          <LanguageSwitcher />
          <Link to={backHref} className="public-header__back">
            <ArrowLeft size={15} />
            {t("backHome")}
          </Link>
        </div>
      )}
    </header>
  );
}

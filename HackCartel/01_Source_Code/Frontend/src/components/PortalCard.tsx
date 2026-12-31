import type { ReactNode } from "react";
import { ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";

type PortalCardProps = {
  role: "citizen" | "officer" | "supervisor" | "admin";
  title: string;
  tag: string;
  description: string;
  loginLabel: string;
  path: string;
  icon: ReactNode;
  secondaryLabel?: string;
  secondaryPath?: string;
};

export default function PortalCard({
  role,
  title,
  tag,
  description,
  loginLabel,
  path,
  icon,
  secondaryLabel,
  secondaryPath,
}: PortalCardProps) {
  return (
    <article className={`public-portal-card public-portal-card--${role}`}>
      <div>
        <header className="public-portal-card__header">
          <span className="public-portal-card__icon" aria-hidden="true">
            {icon}
          </span>
          <span>
            <h2>{title}</h2>
            <p>{tag}</p>
          </span>
        </header>
        <p className="public-portal-card__description">{description}</p>
      </div>
      <div className="public-portal-card__actions">
        <Link to={path} className="public-portal-card__action">
          {loginLabel}
          <ArrowRight size={18} />
        </Link>
        {secondaryLabel && secondaryPath && (
          <Link to={secondaryPath} className="public-portal-card__action secondary">
            {secondaryLabel}
            <ArrowRight size={18} />
          </Link>
        )}
      </div>
    </article>
  );
}

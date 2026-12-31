import {
  AlertCircle,
  FlaskConical,
  Inbox,
  Info,
  Loader2,
} from "lucide-react";

type StateNoticeVariant = "loading" | "empty" | "error" | "info" | "dev-preview";

type StateNoticeProps = {
  variant: StateNoticeVariant;
  title?: string;
  message: string;
  actionLabel?: string;
  onAction?: () => void;
  className?: string;
};

const variantIcon: Record<StateNoticeVariant, typeof Info> = {
  loading: Loader2,
  empty: Inbox,
  error: AlertCircle,
  info: Info,
  "dev-preview": FlaskConical,
};

export default function StateNotice({
  variant,
  title,
  message,
  actionLabel,
  onAction,
  className = "",
}: StateNoticeProps) {
  const Icon = variantIcon[variant];
  const isAlert = variant === "error";

  return (
    <div
      className={`citizen-state citizen-state--${variant} ${className}`.trim()}
      role={isAlert ? "alert" : "status"}
      aria-live={isAlert ? "assertive" : "polite"}
    >
      <span className="citizen-state__icon" aria-hidden="true">
        <Icon size={variant === "dev-preview" ? 16 : 20} className={variant === "loading" ? "citizen-spin" : ""} />
      </span>
      <div className="citizen-state__body">
        {title && <strong className="citizen-state__title">{title}</strong>}
        <p className="citizen-state__message">{message}</p>
        {actionLabel && onAction && (
          <button
            type="button"
            className="citizen-page__button secondary citizen-state__action"
            onClick={onAction}
          >
            {actionLabel}
          </button>
        )}
      </div>
    </div>
  );
}

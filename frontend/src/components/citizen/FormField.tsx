import type { ReactNode } from "react";
import { useLanguage } from "../../i18n/LanguageContext";

type FormFieldProps = {
  id: string;
  label: string;
  required?: boolean;
  hint?: string;
  error?: string;
  className?: string;
  children: ReactNode;
};

export default function FormField({
  id,
  label,
  required = false,
  hint,
  error,
  className = "",
  children,
}: FormFieldProps) {
  const { t } = useLanguage();

  return (
    <div className={`citizen-field ${error ? "has-error" : ""} ${className}`.trim()}>
      <label className="citizen-field__label" htmlFor={id}>
        <span>{label}</span>
        {required && (
          <span className="citizen-field__required" aria-label={t("requiredField")}>
            *
          </span>
        )}
      </label>
      {children}
      {hint && !error && (
        <p id={`${id}-hint`} className="citizen-field__hint">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="citizen-field__error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

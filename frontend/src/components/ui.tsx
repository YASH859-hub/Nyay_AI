import type {
  ButtonHTMLAttributes,
  HTMLAttributes,
  ReactNode,
} from "react";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost";
  tone?: "citizen" | "officer" | "supervisor" | "default";
};

export function Button({
  variant = "primary",
  tone = "default",
  className = "",
  children,
  ...props
}: ButtonProps) {
  return (
    <button
      className={`ns-button ns-button--${variant} ns-button--${tone} ${className}`.trim()}
      {...props}
    >
      {children}
    </button>
  );
}

export function Card({
  className = "",
  children,
  ...props
}: HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={`ns-card ${className}`.trim()} {...props}>
      {children}
    </div>
  );
}

export function Alert({
  children,
  tone = "error",
  className = "",
}: {
  children: ReactNode;
  tone?: "error" | "success";
  className?: string;
}) {
  return (
    <div
      className={`ns-alert ns-alert--${tone} ${className}`.trim()}
      role={tone === "error" ? "alert" : "status"}
    >
      {children}
    </div>
  );
}

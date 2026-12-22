import type { ButtonHTMLAttributes } from "react";

const variants = {
  primary: "bg-accent text-accent-fg hover:bg-accent-hover",
  secondary: "border border-border-strong text-text-primary hover:bg-bg-surface-2",
  ghost: "text-text-secondary hover:bg-bg-surface-2 hover:text-text-primary",
  danger: "bg-danger-solid text-danger-solid-fg",
} as const;

const sizes = {
  sm: "min-h-8 px-2.5",
  md: "min-h-9 px-3",
  lg: "min-h-11 px-4",
} as const;

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  className = "",
  disabled = false,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: keyof typeof variants;
  size?: keyof typeof sizes;
  loading?: boolean;
}) {
  return (
    <button
      type="button"
      disabled={disabled || loading}
      aria-busy={loading}
      className={`inline-flex items-center justify-center gap-2 rounded-sm text-sm font-medium transition-colors duration-(--ar-duration-fast) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-11 ${sizes[size]} ${variants[variant]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}

import { useId, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes } from "react";

const control =
  "min-h-9 rounded-sm border border-border-strong bg-bg-surface-1 px-2.5 text-sm text-text-primary disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-11";

function Labelled({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-xs text-text-secondary">
        {label}
      </label>
      {children}
    </div>
  );
}

export function Input({
  label,
  error,
  ...props
}: InputHTMLAttributes<HTMLInputElement> & { label: string; error?: string }) {
  const id = useId();
  return (
    <Labelled id={id} label={label}>
      <input
        id={id}
        className={control}
        aria-invalid={error !== undefined}
        {...(error === undefined ? {} : { "aria-describedby": `${id}-error` })}
        {...props}
      />
      {error !== undefined && (
        <p id={`${id}-error`} className="text-xs text-block">
          {error}
        </p>
      )}
    </Labelled>
  );
}

export function Select({
  label,
  options,
  ...props
}: SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
  options: readonly (readonly [string, string])[];
}) {
  const id = useId();
  return (
    <Labelled id={id} label={label}>
      <select id={id} className={control} {...props}>
        {options.map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </select>
    </Labelled>
  );
}

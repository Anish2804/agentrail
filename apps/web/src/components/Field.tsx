import {
  useId,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";

const control =
  "min-h-9 rounded-sm border border-border-strong bg-bg-surface-1 px-2.5 text-sm text-text-primary disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-11";

function Labelled({
  id,
  label,
  hint,
  error,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  error?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs text-text-secondary">
        {label}
      </label>
      {children}
      {hint !== undefined && (
        <p id={`${id}-hint`} className="text-xs text-text-tertiary">
          {hint}
        </p>
      )}
      {error !== undefined && (
        <p id={`${id}-error`} className="text-xs text-block">
          {error}
        </p>
      )}
    </div>
  );
}

const note = (hint?: string, error?: string) => ({
  ...(hint === undefined ? {} : { hint }),
  ...(error === undefined ? {} : { error }),
});

function described(id: string, hint?: string, error?: string) {
  const ids = [hint === undefined ? "" : `${id}-hint`, error === undefined ? "" : `${id}-error`].filter(
    Boolean,
  );
  return {
    "aria-invalid": error !== undefined,
    ...(ids.length === 0 ? {} : { "aria-describedby": ids.join(" ") }),
  };
}

export function Input({
  label,
  hint,
  error,
  ...props
}: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string; error?: string }) {
  const id = useId();
  return (
    <Labelled id={id} label={label} {...note(hint, error)}>
      <input id={id} className={control} {...described(id, hint, error)} {...props} />
    </Labelled>
  );
}

export function Textarea({
  label,
  hint,
  error,
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement> & { label: string; hint?: string; error?: string }) {
  const id = useId();
  return (
    <Labelled id={id} label={label} {...note(hint, error)}>
      <textarea
        id={id}
        className={`${control} min-h-20 py-2 font-mono`}
        spellCheck={false}
        {...described(id, hint, error)}
        {...props}
      />
    </Labelled>
  );
}

export function Checkbox({ label, ...props }: InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <label className="flex min-h-9 items-center gap-2 text-sm text-text-primary pointer-coarse:min-h-11">
      <input type="checkbox" className="size-4 accent-accent" {...props} />
      {label}
    </label>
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

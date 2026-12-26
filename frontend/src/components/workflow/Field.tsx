export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="font-medium">{label}</span>
      {hint && <span className="ml-2 text-ink-3">{hint}</span>}
      <span className="mt-1 block">{children}</span>
    </label>
  );
}

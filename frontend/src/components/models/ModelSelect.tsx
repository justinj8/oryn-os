import { useQuery } from "@tanstack/react-query";
import { api, type S } from "@/api/client";

export type ModelInfo = S["ModelOut"];

export function useModels() {
  return useQuery({ queryKey: ["models"], queryFn: () => api.get<ModelInfo[]>("/api/models"), staleTime: 5 * 60_000 });
}

const money = (v: string | number) => {
  const n = Number(v);
  return n === 0 ? "free" : `$${n < 1 ? n.toFixed(2) : n.toFixed(n % 1 ? 2 : 0)}`;
};

/** "$2 / $10 per M tokens · live" — what a person needs to pick a model. */
export function modelHint(m: ModelInfo): string {
  const free = Number(m.input_usd_per_mtok) === 0 && Number(m.output_usd_per_mtok) === 0;
  const price = free ? "self-hosted" : `${money(m.input_usd_per_mtok)} / ${money(m.output_usd_per_mtok)} per M tokens`;
  return [price, m.note, m.status === "offline" ? `offline (set ${m.setting})` : "live"].filter(Boolean).join(" · ");
}

/** A model picker grouped by provider. With ``emptyLabel``, an empty choice means "use the default". */
export function ModelSelect({
  value,
  onChange,
  id,
  emptyLabel,
  exclude = [],
  disabled,
}: {
  value: string | null | undefined;
  onChange: (id: string | null) => void;
  id?: string;
  emptyLabel?: string;
  exclude?: string[];
  disabled?: boolean;
}) {
  const models = useModels();
  const groups = new Map<string, ModelInfo[]>();
  for (const m of models.data ?? []) if (!exclude.includes(m.id)) groups.set(m.provider_label, [...(groups.get(m.provider_label) ?? []), m]);
  const known = (models.data ?? []).some((m) => m.id === value);
  return (
    <select id={id} className="field w-full" value={value ?? ""} disabled={disabled} onChange={(e) => onChange(e.target.value || null)}>
      {emptyLabel !== undefined && <option value="">{emptyLabel}</option>}
      {value && !known && <option value={value}>{value}</option>}
      {[...groups].map(([provider, list]) => (
        <optgroup key={provider} label={provider}>
          {list.map((m) => (
            <option key={m.id} value={m.id}>
              {m.label}
              {m.status === "offline" ? " (offline)" : ""}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

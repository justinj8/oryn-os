import { CircleAlert, CircleCheck } from "lucide-react";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

type Action = { label: string; onClick: () => void };
type Toast = { id: number; text: string; tone: "info" | "error"; action?: Action };
const Ctx = createContext<(text: string, tone?: Toast["tone"], action?: Action) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const drop = useCallback((id: number) => setItems((xs) => xs.filter((x) => x.id !== id)), []);
  const push = useCallback(
    (text: string, tone: Toast["tone"] = "info", action?: Action) => {
      const id = Date.now() + Math.random();
      setItems((xs) => [...xs.slice(-2), { id, text, tone, action }]);
      setTimeout(() => drop(id), action ? 9000 : 4500); // longer when there is something to press
    },
    [drop],
  );
  return (
    <Ctx.Provider value={push}>
      {children}
      <div className="pointer-events-none fixed inset-x-0 bottom-5 z-[60] flex flex-col items-center gap-2 px-4" role="status" aria-live="polite">
        {items.map((t) => (
          <div
            key={t.id}
            className="pointer-events-auto flex max-w-md animate-[rise_220ms_var(--ease-out)] items-center gap-2.5 rounded-xl bg-ink py-2.5 pr-4 pl-3 text-sm text-paper shadow-[0_12px_32px_-8px_rgb(0_0_0/0.35)]"
          >
            {t.tone === "error" ? (
              <CircleAlert size={16} className="shrink-0 text-fail" aria-hidden />
            ) : (
              <CircleCheck size={16} className="shrink-0 text-clear" aria-hidden />
            )}
            <span>{t.text}</span>
            {t.action && (
              <button
                type="button"
                onClick={() => {
                  drop(t.id);
                  t.action?.onClick();
                }}
                className="shrink-0 rounded-md px-1.5 py-0.5 font-semibold underline decoration-paper/40 underline-offset-2 hover:decoration-paper"
              >
                {t.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}

export const useToast = () => useContext(Ctx);

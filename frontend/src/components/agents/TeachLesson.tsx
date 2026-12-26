import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button } from "@/components/ui";
import { useToast } from "@/components/ui/toast";

export const MAX_LESSON = 500;

/** One lesson in a text box. ``onSave`` gets the text; the caller decides where it goes. */
export function LessonForm({
  label,
  initial = "",
  action,
  saving,
  onSave,
  onCancel,
}: {
  label: string;
  initial?: string;
  action: string;
  saving: boolean;
  onSave: (content: string) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const [text, setText] = useState(initial.slice(0, MAX_LESSON));
  const left = MAX_LESSON - text.length;
  return (
    <form
      className="space-y-2.5"
      onSubmit={(e) => {
        e.preventDefault();
        onSave(text.trim());
      }}
    >
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <textarea
        id={id}
        rows={2}
        className="field w-full"
        value={text}
        maxLength={MAX_LESSON}
        onChange={(e) => setText(e.target.value)}
        placeholder="Never offer a visit on a Sunday."
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" type="submit" disabled={!text.trim() || saving}>
          {saving ? "Saving…" : action}
        </Button>
        <Button variant="ghost" type="button" onClick={onCancel}>
          Cancel
        </Button>
        {left <= 80 && <span className="text-[12.5px] text-ink-3">{left} characters left</span>}
      </div>
    </form>
  );
}

/**
 * "Remember this for next time": teach an agent something it follows from its next turn on.
 * Pass the run it came from, and a suggestion for the person to check and edit. Shows nothing to people who can't teach.
 */
export function TeachLesson({ agentId, runId, suggestion, onDone }: { agentId: string; runId?: string; suggestion?: string; onDone: () => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const teach = useMutation({
    mutationFn: (content: string) => api.post<S["LessonOut"]>(`/api/agents/${agentId}/lessons`, { content, source_run_id: runId ?? null }),
    onSuccess: () => {
      toast("Saved. It will follow this from its next turn on.");
      qc.invalidateQueries({ queryKey: ["agent-lessons", agentId] });
      onDone();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  if (!can("operator")) return null;
  return (
    <LessonForm label="What should it remember for next time?" initial={suggestion} action="Remember this" saving={teach.isPending} onSave={(c) => teach.mutate(c)} onCancel={onDone} />
  );
}

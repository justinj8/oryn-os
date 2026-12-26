import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GraduationCap, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { LessonForm, TeachLesson } from "@/components/agents/TeachLesson";
import { Button, Empty, ErrorNote, Section, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago } from "@/lib/format";

function Lesson({ agentId, lesson }: { agentId: string; lesson: S["LessonOut"] }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const path = `/api/agents/${agentId}/lessons/${lesson.id}`;
  const refresh = () => qc.invalidateQueries({ queryKey: ["agent-lessons", agentId] });
  const save = useMutation({
    mutationFn: (content: string) => api.patch<S["LessonOut"]>(path, { content }),
    onSuccess: () => {
      setEditing(false);
      return refresh();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const remove = useMutation({
    mutationFn: () => api.del(path),
    onSuccess: refresh,
    onError: (e) => toast((e as Error).message, "error"),
  });
  if (editing) {
    return (
      <li className="py-3">
        <LessonForm label="Edit this lesson" initial={lesson.content} action="Save" saving={save.isPending} onSave={(c) => save.mutate(c)} onCancel={() => setEditing(false)} />
      </li>
    );
  }
  return (
    <li className="flex items-start justify-between gap-3 py-2.5 text-sm">
      <div className="min-w-0">
        <p className="break-words">{lesson.content}</p>
        <p className="text-[12.5px] text-ink-3">
          {lesson.created_by_name ? `Taught by ${lesson.created_by_name}` : "Taught"} {ago(lesson.created_at)}
          {lesson.source_run_id && (
            <>
              {" · "}
              <Link className="text-accent hover:underline" to={`/runs/${lesson.source_run_id}`}>
                Open the run it came from
              </Link>
            </>
          )}
        </p>
      </div>
      {lesson.can_change && (
        <span className="flex shrink-0 items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)} aria-label={`Edit “${lesson.content}”`}>
            Edit
          </Button>
          <Button size="sm" variant="ghost" onClick={() => window.confirm(`Remove “${lesson.content}”?`) && remove.mutate()} disabled={remove.isPending} aria-label={`Remove “${lesson.content}”`}>
            <Trash2 size={14} />
          </Button>
        </span>
      )}
    </li>
  );
}

/** What people have taught this agent. It follows every one of these on every turn. */
export function LessonsPanel({ agent }: { agent: S["AgentOut"] }) {
  const { can } = useAuth();
  const [adding, setAdding] = useState(false);
  const q = useQuery({ queryKey: ["agent-lessons", agent.id], queryFn: () => api.get<S["LessonOut"][]>(`/api/agents/${agent.id}/lessons`) });
  return (
    <Section
      title={
        <span className="inline-flex items-center gap-2">
          <GraduationCap size={15} aria-hidden /> What it's learned
        </span>
      }
      aside={
        can("operator") &&
        !adding && (
          <Button size="sm" onClick={() => setAdding(true)}>
            <Plus size={14} aria-hidden /> Teach it something
          </Button>
        )
      }
    >
      <ErrorNote error={q.error} />
      {adding && (
        <div className="mb-3 rounded-xl border border-line p-4">
          <TeachLesson agentId={agent.id} onDone={() => setAdding(false)} />
        </div>
      )}
      {q.isLoading ? (
        <Skeleton className="h-16" />
      ) : q.data?.length ? (
        <ul className="divide-y divide-line">
          {q.data.map((l) => (
            <Lesson key={l.id} agentId={agent.id} lesson={l} />
          ))}
        </ul>
      ) : (
        !adding && !q.error && <Empty title="Nothing yet">Teach it something once and it follows it from its next turn on.</Empty>
      )}
    </Section>
  );
}

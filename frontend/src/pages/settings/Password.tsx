import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, ErrorNote, Section } from "@/components/ui";
import { useToast } from "@/components/ui/toast";

export function Password() {
  const { user, renew } = useAuth();
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const change = useMutation({
    mutationFn: () => api.post<S["PasswordOut"]>("/api/auth/password", { current_password: current, new_password: next }),
    onSuccess: ({ access_token }) => {
      renew(access_token);
      setCurrent("");
      setNext("");
      toast("Password changed. Anywhere else you were signed in needs the new one.");
    },
  });
  return (
    <Section title="Your password">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          change.mutate();
        }}
        className="grid gap-3 text-sm"
      >
        <input type="email" autoComplete="username" value={user?.email ?? ""} readOnly hidden />
        <label className="grid gap-1.5">
          Current password
          <input required type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} className="field" />
        </label>
        <label className="grid gap-1.5">
          New password, at least 10 characters
          <input required type="password" autoComplete="new-password" minLength={10} maxLength={200} value={next} onChange={(e) => setNext(e.target.value)} className="field" />
        </label>
        <ErrorNote error={change.error} />
        <div className="flex items-center gap-3">
          <Button type="submit" variant="primary" disabled={change.isPending}>
            Change password
          </Button>
          <span className="text-[12px] text-ink-3">You stay signed in here and are signed out everywhere else.</span>
        </div>
      </form>
    </Section>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth, type Role } from "@/auth/AuthProvider";
import { Button, ErrorNote, Section } from "@/components/ui";
import { useToast } from "@/components/ui/toast";

const ROLES: { value: Role; can: string }[] = [
  { value: "viewer", can: "Sees everything, changes nothing" },
  { value: "operator", can: "Starts work and approves everyday actions" },
  { value: "admin", can: "Also changes agents and workflows, and manages people" },
  { value: "owner", can: "Also manages API keys and other owners" },
];

const day = (iso: string) => new Date(iso).toLocaleDateString("en-US", { month: "long", day: "numeric" });

/** The link is shown once: only its fingerprint is stored, so it can't be looked up later. */
function NewLink({ invite, onDone }: { invite: S["InviteCreated"]; onDone: () => void }) {
  const toast = useToast();
  const link = window.location.origin + invite.path;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link);
      toast("Link copied");
    } catch {
      toast("Couldn't copy it. Select the link and copy it yourself.", "error");
    }
  };
  return (
    <div className="mt-4 rounded-2xl border border-hold/40 bg-hold/10 p-4 text-sm">
      <p className="font-medium">Send this link to {invite.email}</p>
      <p className="mt-1 text-ink-2">
        Oryn doesn't email invites, so copy it and pass it on yourself. It works once, until {day(invite.expires_at)}. You won't see it again.
      </p>
      <input readOnly aria-label="Invite link" value={link} onFocus={(e) => e.target.select()} className="field mt-3 w-full font-mono text-xs" />
      <div className="mt-3 flex gap-2">
        <Button variant="primary" onClick={copy}>
          Copy link
        </Button>
        <Button onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}

function Invites() {
  const { can, tenant } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("operator");
  const [made, setMade] = useState<S["InviteCreated"] | null>(null);
  const open = useQuery({ queryKey: ["invites", tenant?.tenant_id], queryFn: () => api.get<S["InviteOut"][]>("/api/invites") });
  const refresh = () => qc.invalidateQueries({ queryKey: ["invites"] });
  const create = useMutation({
    mutationFn: () => api.post<S["InviteCreated"]>("/api/invites", { email: email.trim(), role }),
    onSuccess: (invite) => {
      setMade(invite);
      setEmail("");
      refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: (i: S["InviteOut"]) => api.del(`/api/invites/${i.id}`),
    onSuccess: (_, i) => {
      if (made?.id === i.id) setMade(null);
      toast(`The invite for ${i.email} no longer works`);
      refresh();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <div className="mt-4 border-t border-line pt-4">
      <h3 className="text-[13px] font-semibold">Invite someone</h3>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
        className="mt-2 flex flex-wrap items-center gap-2 text-sm"
      >
        <input required type="email" placeholder="Email" aria-label="Email to invite" value={email} onChange={(e) => setEmail(e.target.value)} className="field min-w-0 flex-1 basis-full sm:basis-0" />
        <select aria-label="Role for the invite" value={role} onChange={(e) => setRole(e.target.value as Role)} className="field capitalize">
          {ROLES.filter((r) => can(r.value)).map((r) => (
            <option key={r.value}>{r.value}</option>
          ))}
        </select>
        <Button type="submit" variant="primary" disabled={create.isPending}>
          Create link
        </Button>
      </form>
      <p className="mt-2 text-[12px] text-ink-3">{ROLES.find((r) => r.value === role)?.can}.</p>
      <ErrorNote error={create.error} />
      {made && <NewLink invite={made} onDone={() => setMade(null)} />}
      <ErrorNote error={open.error} what="The open invites" onRetry={open.refetch} />
      {!!open.data?.length && (
        <ul aria-label="Open invites" className="mt-4 text-sm">
          {open.data.map((i) => (
            <li key={i.id} className="flex items-center justify-between gap-3 border-t border-line py-2">
              <span className="min-w-0">
                <span className="block truncate font-medium">{i.email}</span>
                <span className="block text-ink-3">
                  Invited as {i.role}
                  {i.invited_by && ` by ${i.invited_by}`}.{" "}
                  {new Date(i.expires_at) < new Date() ? "The link has expired." : `Works until ${day(i.expires_at)}.`}
                </span>
              </span>
              {can(i.role) && (
                <Button size="sm" variant="danger" onClick={() => revoke.mutate(i)} aria-label={`Revoke the invite for ${i.email}`}>
                  Revoke
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function People() {
  const { can, tenant, user } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["members", tenant?.tenant_id], queryFn: () => api.get<S["MemberOut"][]>("/api/members") });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["members"] });
    qc.invalidateQueries({ queryKey: ["invites"] });
  };
  const failed = (e: Error) => {
    toast(e.message, "error");
    refresh();
  };
  const change = useMutation({
    mutationFn: (v: { id: string; role: string }) => api.patch<S["MemberOut"]>(`/api/members/${v.id}`, { role: v.role }),
    onSuccess: (m) => {
      toast(`${m.name}'s role is now ${m.role}`);
      refresh();
    },
    onError: failed,
  });
  const remove = useMutation({
    mutationFn: (m: S["MemberOut"]) => api.del(`/api/members/${m.user_id}`),
    onSuccess: (_, m) => {
      toast(`Removed ${m.name}`);
      refresh();
    },
    onError: failed,
  });
  const confirmed = (m: S["MemberOut"]) =>
    window.confirm(`Remove ${m.name} from ${tenant?.name ?? "this workspace"}? They lose access at once. Any API keys they made keep working until an owner revokes them.`);
  return (
    <Section title="People">
      <ErrorNote error={q.error} what="The people here" onRetry={q.refetch} />
      <ul aria-label="People in this workspace" className="text-sm">
        {q.data?.map((m) => {
          // You can only act on other people, and only up to your own role.
          const reach = can("admin") && can(m.role) && m.user_id !== user?.id;
          return (
            <li key={m.user_id} className="flex items-center justify-between gap-3 border-b border-line py-2 last:border-0">
              <span className="min-w-0">
                <span className="block truncate font-medium">
                  {m.name}
                  {m.user_id === user?.id && <span className="font-normal text-ink-3"> (you)</span>}
                </span>
                <span className="block truncate text-ink-3">{m.email}</span>
              </span>
              {reach ? (
                <span className="flex shrink-0 items-center gap-2">
                  <select value={m.role} onChange={(e) => change.mutate({ id: m.user_id, role: e.target.value })} aria-label={`Role for ${m.name}`} className="field capitalize">
                    {ROLES.filter((r) => can(r.value)).map((r) => (
                      <option key={r.value}>{r.value}</option>
                    ))}
                  </select>
                  <Button size="sm" variant="danger" onClick={() => confirmed(m) && remove.mutate(m)} aria-label={`Remove ${m.name}`}>
                    Remove
                  </Button>
                </span>
              ) : (
                <span className="capitalize">{m.role}</span>
              )}
            </li>
          );
        })}
      </ul>
      {can("admin") && <Invites />}
    </Section>
  );
}

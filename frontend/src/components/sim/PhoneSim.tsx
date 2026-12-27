import { useState } from "react";
import { ApiError, DEMO, api, getAuth, type S } from "@/api/client";
import { cx } from "@/components/ui";
import { Composer, Thread } from "./ChatSim";
import { useKept, useSentTo, withLater, type Line } from "./lines";

/** Posts the exact form payloads Twilio sends, to the real webhook handlers, and returns what is said back, if anything.
 * A call's turns are numbered, as Twilio's are. */
async function twilio(path: string, form: Record<string, string>, turn = 0): Promise<string> {
  if (DEMO) return (await api.post<S["AgentReply"]>(path, form)).text;
  const { token, tenantId } = getAuth();
  const res = await fetch(turn ? `${path}?turn=${turn}` : path, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(tenantId ? { "X-Tenant-Id": tenantId } : {}) },
    body: new URLSearchParams(form).toString(),
  });
  const text = await res.text();
  if (!res.ok) throw new ApiError(res.status, detail(text));
  const xml = new DOMParser().parseFromString(text, "application/xml");
  return [...xml.querySelectorAll("Message, Say")].map((n) => n.textContent).filter(Boolean).join(" ");
}

function detail(text: string): unknown {
  try {
    return JSON.parse(text).detail;
  } catch {
    return null;
  }
}

const HUNG_UP = { sid: "", turn: 0 };
const NONE: Line[] = [];

export function PhoneSim({ slug }: { slug: string }) {
  const [mode, setMode] = useKept<"sms" | "voice">(`${slug}/phone/mode`, "sms");
  const [fresh] = useState(() => `+1555${Math.floor(1000000 + Math.random() * 8999999)}`);
  const [phone, setPhone] = useKept(`${slug}/phone/number`, fresh);
  const [call, setCall] = useKept(`${slug}/phone/call`, HUNG_UP);
  const [lines, setLines] = useKept<Line[]>(`${slug}/phone`, NONE);
  const [busy, setBusy] = useState(false);
  const add = (line: Omit<Line, "at">) => setLines((l) => [...l, { ...line, at: Date.now() }]);
  const answer = (text: string) => text && add({ who: "agent", text }); // nothing comes back while a person has it
  const later = useSentTo(phone, mode, lines[0]?.at ?? null);

  async function send(text: string) {
    setBusy(true);
    setPhone(phone);
    try {
      if (mode === "sms") {
        add({ who: "you", text });
        answer(await twilio(`/api/webhooks/${slug}/twilio/sms`, { From: phone, To: "+15550000000", Body: text, MessageSid: `SM${crypto.randomUUID().replace(/-/g, "")}` }));
        return;
      }
      const sid = call.sid || `CA${crypto.randomUUID().replace(/-/g, "")}`;
      if (!call.sid) answer(await twilio(`/api/webhooks/${slug}/twilio/voice`, { CallSid: sid, From: phone }));
      const turn = call.turn + 1;
      setCall({ sid, turn });
      add({ who: "you", text });
      answer(await twilio(`/api/webhooks/${slug}/twilio/voice`, { CallSid: sid, From: phone, SpeechResult: text }, turn));
    } catch (e) {
      add({ who: "agent", text: (e as Error).message, status: "Not sent" });
    } finally {
      setBusy(false);
    }
  }

  const all = withLater(lines, later);
  return (
    <div>
      <div className="mb-2 flex items-center justify-between text-sm">
        <div className="inline-flex rounded-md border border-line p-0.5">
          {(["sms", "voice"] as const).map((m) => (
            <button
              key={m}
              onClick={() => {
                setMode(m);
                setLines([]);
                setCall(HUNG_UP);
              }}
              className={cx("rounded px-2 py-0.5", mode === m ? "bg-ink text-paper" : "text-ink-2")}
            >
              {m === "sms" ? "Text message" : "Phone call"}
            </button>
          ))}
        </div>
        <span className="text-ink-3">from {phone}</span>
      </div>
      <Thread lines={all.length ? all : [{ who: "agent", text: mode === "sms" ? "Text the business as a customer would." : "Speak (type) what the caller says." }]} />
      <Composer onSend={send} busy={busy} placeholder={mode === "sms" ? "Text message" : "What the caller says"} />
    </div>
  );
}

/**
 * The phrases that say who has to approve what. A port of backend/oryn/builder/approvals.py, kept in the same order.
 *
 * A refund or a discount is a rule every agent is held to. Anything else is a step the run waits at.
 */
import type { S } from "@/api/client";
import { MONEY, money } from "./phrases";

export const APPROVER: Record<string, S["Role"]> = { manager: "operator", operator: "operator", admin: "admin", owner: "owner" };

const rx = (source: string, flags = "i") => new RegExp(source, flags);
const whole = (sources: string[]) => sources.map((p) => rx(`^${p}$`));
const WHO = "(?<who>manager|admin|owner|operator)";
const A = "(?:a|an|the|our|any)\\s+";
const APPROVAL = "(?:approval|sign[- ]?off|permission|go[- ]ahead|ok|okay)";
const THEIRS = `(?:${A})?${WHO}(?:'s?|s'?)?\\s+${APPROVAL}`; // "a manager's approval"
const FROM = `(?:an?\\s+|the\\s+)?${APPROVAL}\\s+from\\s+${A}${WHO}`; // "approval from the owner"
const GET = "(?:get|require|request|obtain|need|wait for)";
const APPROVE = "(?:approve|sign off on|ok)";
const MUST = "(?:must|has to|have to|needs? to|should)";
const ABOUT = "(?:\\s+(?:first|(?<link>before|to|for)\\s+(?<what>.+)))?";
const NEVER = "(?:never|don'?t|do not|no)\\s+(?<what>.+?)\\s+without";
/** "issue it once the owner approves", "… only with the owner's approval" */
const ONCE = [
  `(?<what>.+?),?\\s+(?:but\\s+)?(?:only\\s+)?(?:after|once|if|when|as soon as)\\s+${A}${WHO}\\s+(?:has\\s+)?(?:approve[sd]?|agree[sd]?|sa(?:ys?|id) (?:yes|ok|okay)|sign(?:s|ed)? off)(?:\\s+(?:on\\s+)?(?:it|this|that|them))?`,
  `(?<what>.+?),?\\s+(?:but\\s+)?(?:only\\s+)?(?:with|after getting)\\s+${THEIRS}`,
  `(?<what>.+?),?\\s+(?:but\\s+)?(?:only\\s+)?(?:with|after getting)\\s+${FROM}`,
];
const ASKED = whole([
  `${GET}\\s+${THEIRS}${ABOUT}`,
  `${GET}\\s+${FROM}${ABOUT}`,
  `ask\\s+${A}${WHO}\\s+for\\s+(?:an?\\s+|their\\s+)?${APPROVAL}${ABOUT}`,
  `(?:have|let|ask|get)\\s+${A}${WHO}\\s+(?:to\\s+)?${APPROVE}(?:\\s+(?<what>.+))?`,
  `${A}${WHO}\\s+${MUST}\\s+${APPROVE}(?:\\s+(?<what>.+))?`,
  `(?:get|require|request)\\s+(?:an?\\s+)?${APPROVAL}${ABOUT}`,
  `(?:ask|check with)\\s+${A}${WHO}\\s+(?:first\\s+)?(?<link>before)\\s+(?<what>.+)`,
  `(?:ask|check with)\\s+${A}${WHO}\\s+first`,
  `${NEVER}\\s+(?:first\\s+)?(?:asking|checking with)\\s+${A}${WHO}`,
  `${NEVER}\\s+${THEIRS}`,
  `${NEVER}\\s+${FROM}`,
]);
/** Said about refunds and discounts these are rules; about anything else, too loose to place. */
const ASKED_ON_MONEY = whole([
  `(?<what>.+?)\\s+(?:needs?|requires?|must have)\\s+${THEIRS}`,
  `(?<what>.+?)\\s+(?:needs?|requires?|must have)\\s+${FROM}`,
  `(?<what>.+?)\\s+${MUST}\\s+be\\s+(?:approved|signed off|ok'?d)\\s+by\\s+${A}${WHO}`,
  ...ONCE.map((p) => `(?:only\\s+)?${p}`),
]);
const ONCE_APPROVED = whole(ONCE);
const ONE_PERSON = rx(`^(?:get|require|request|wait for)\\s+.*\\b${APPROVAL}\\b`);

const OVER = "(?:over|above|(?:of\\s+)?more than|(?:greater|bigger|larger|higher) than|exceeding)";
const GIVE = "(?:offer|giv|appl|approv|mak|issu|process|send|pay|grant|allow)(?:e|y|ing|ying)?(?:\\s+out)?";
const WHOM = "(?:them|anyone|people|(?:the\\s+)?customers?)";
const ON_MONEY = ([["discount", "\\d+(?:\\.\\d+)?\\s*(?:%|percent)"], ["refund", MONEY.replace("(\\d", "(?:\\d").replace("(k)", "(?:k)")]] as const).map(
  ([kind, n]) =>
    [
      kind,
      rx(
        `^(?:${GIVE}\\s+(?:${WHOM}\\s+)?)?(?:any\\s+|an?\\s+|the\\s+|all\\s+)?${kind}(?:s|ing)?(?:\\s+${WHOM})?` +
          `(?:\\s+(?:that\\s+(?:is|are)\\s+)?${OVER}\\s+(?<over>${n})|\\s+(?:of\\s+)?(?:at least\\s+(?<least>${n})|(?<ormore>${n})\\s+or\\s+(?:more|over|above)))?$`,
      ),
    ] as const,
);
const NEXT_ON_MONEY = rx(`,?\\s+(?:or|and)\\s+(?=(?:${GIVE}\\s+)?(?:any\\s+|an?\\s+|the\\s+)?(?:refund|discount))`);
const MONEY_WORD = /\b(refund|discount)(?:s|ed|ing)?\b/i;
const USUAL: Record<string, [how: (who: string) => string, without: string]> = {
  refund: [(who) => `'ask ${who} before issuing refunds over $50'`, "Without it, a manager can approve a refund of up to $500, and an admin a bigger one."],
  discount: [(who) => `'ask ${who} before offering discounts over 10%'`, "Without it, a manager can approve any discount."],
};

/** Someone has to say yes. `what` is what to, in the person's words; empty when they didn't say. */
export type Asked = { who: string; link: string; what: string };
export type MoneyRule = { kind: "refund" | "discount"; role: S["Role"]; over: number };

export const roleOf = (ask: Asked) => APPROVER[ask.who];
export const titleOf = (ask: Asked) => (roleOf(ask) === "operator" ? "Manager" : ask.who.slice(0, 1).toUpperCase() + ask.who.slice(1));

/** "Get the owner's approval before sending the quote", and the other ways of saying it. */
export function asked(text: string): Asked | null {
  for (const pattern of [...ASKED, ...ASKED_ON_MONEY]) {
    const m = pattern.exec(text)?.groups;
    if (!m) continue;
    const what = (m.what ?? "").replace(/^[ .,;]+|[ .,;]+$/g, "");
    if (ASKED_ON_MONEY.includes(pattern) && !MONEY_WORD.test(what)) continue;
    const link = !what && /\bfirst$/i.test(text) ? "first" : (m.link ?? (pattern.source.includes("without") ? "to" : "for")).toLowerCase();
    return { who: (m.who ?? "manager").toLowerCase(), link, what };
  }
  return null;
}

/** "send a quote once a manager approves": the work is `what`. */
export function onceApproved(text: string): Asked | null {
  for (const pattern of ONCE_APPROVED) {
    const m = pattern.exec(text)?.groups;
    if (m) return { who: m.who.toLowerCase(), link: "to", what: m.what };
  }
  return null;
}

/** "Get Dana's approval": understood, but a request goes to a role. */
export const onePerson = (text: string) => ONE_PERSON.test(text);
export const aboutMoney = (words: string) => MONEY_WORD.exec(words)?.[1].toLowerCase() ?? null;

/** The rules in "issuing refunds over $50 or discounts over 5%". Null when any of it can't be read. */
export function moneyRules(ask: Asked): MoneyRule[] | null {
  const out: MoneyRule[] = [];
  for (const part of ask.what.split(NEXT_ON_MONEY)) {
    const found = ON_MONEY.map(([kind, pattern]) => [kind, pattern.exec(part)?.groups] as const).find(([, m]) => m);
    if (!found) return null;
    const [kind, m] = found;
    const least = m!.least ?? m!.ormore;
    const n = rx(MONEY).exec(m!.over ?? least ?? "0")!;
    const over = money(n[1], n[2]);
    out.push({ kind, role: roleOf(ask), over: least ? Number((over - 0.01).toFixed(2)) : over }); // rules fire above their line, so "$200 or more" is "over $199.99"
  }
  return out;
}

/** Why a rule about refunds or discounts was left out, how to say it, and what holds until then. */
export function cannotRead(ask: Asked): string {
  const kind = aboutMoney(ask.what) ?? "refund";
  const [how, without] = USUAL[kind];
  return `I couldn't read this as a rule for ${kind}s. Say it like ${how({ operator: "a manager", admin: "an admin", owner: "the owner" }[roleOf(ask) as string]!)}. ${without}`;
}

// ---- whether the work is already done by then --------------------------------------------------------------------

const set = (words: string) => new Set(words.split(" "));
const SEND = set("send email mail text sm messag shar deliver forward");
/** Work someone can still say no to. */
const PREPARE = set(
  "draft writ prepar creat mak compos work calculat estimat build design look check review research find qualify assess scor summariz gather collect read plan suggest recommend decid figur put generat",
);
const DO = new Set([...SEND, ...set("book schedul reschedul issu pay charg publish post order cancel delet sign clos cal reply answer respond bil refund")]);
const WORK = new Set([...PREPARE, ...DO, ...set("propos remind handl updat")]);
const IRREGULAR: Record<string, string> = { sent: "send", made: "mak", wrote: "writ", written: "writ", paid: "pay", sms: "sm" };
/** Words that say nothing about which work it is. */
const SMALL = set(
  "a an the to of for in on at by with from and or any all them they their it its this that these those him her we us our you your " +
    "is are be been gets get out up about over under more less than first before after each every customer client lead contact person ticket agent",
);
const PARTS = /\s*[,;.]\s*|\s+(?:and|then|but|or)\s+/gi;
const NOT = /^(?:don'?t|do not|never|not|without|no|only if|unless|if)\b/i;

function stem(word: string): string {
  let w = word.toLowerCase().replace(/'s$/, "");
  if (Object.hasOwn(IRREGULAR, w)) return IRREGULAR[w];
  for (const end of ["ing", "ies", "ied", "ed", "es", "s", "e"]) {
    const cut = w.endsWith(end) ? w.slice(0, -end.length) : w;
    if (cut !== w && cut.length > 1 && /[aeiouy]/.test(cut)) {
      w = end === "ies" || end === "ied" ? `${cut}y` : cut;
      break;
    }
  }
  return w.length > 2 && w[w.length - 1] === w[w.length - 2] && !/[aeiou]$/.test(w) ? w.slice(0, -1) : w;
}
const stems = (text: string) =>
  (text.replace(/\b(?:go|goes|going)\s+out\b/gi, "sent").match(/[a-z][\w'-]*/gi) ?? []).filter((w) => !SMALL.has(w.toLowerCase())).map(stem);

/** Whether a clause asks for something an agent could be given: "qualify them", "send a quote". */
export const isWork = (text: string) => WORK.has(stems(text)[0]);
/** Whether a goal asks for a single thing: "send a quote", not "qualify the lead and send a quote". */
export const oneAction = (goal: string) => goal.split(PARTS).filter((p) => p.trim() && !NOT.test(p)).length === 1;

/** Whether "send a quote" is the work a yes "before sending it" is about. Null when it can't be told. */
export function alreadyDoes(goal: string, ask: Asked): boolean | null {
  const what = stems(ask.what);
  let found: boolean | null = false;
  for (const part of goal.split(PARTS)) {
    const [verb, ...things] = stems(part);
    if (!verb || NOT.test(part)) continue;
    const verbs = PREPARE.has(verb) ? [verb] : [verb, ...[...part.matchAll(/\bto\s+(\w+)/gi)].map((m) => stem(m[1]))];
    const same = what.filter((w) => verbs.includes(w) || (SEND.has(w) && verbs.some((v) => SEND.has(v))));
    const named = what.filter((w) => !same.includes(w));
    const shared = named.some((w) => things.includes(w));
    if (same.length && (!named.length || !things.length || shared)) return true;
    if (ask.link === "for" && shared && !PREPARE.has(verb)) {
      if (DO.has(verb)) return true;
      found = null;
    }
  }
  return found;
}

// ---- an approval that is only advice to an agent -----------------------------------------------------------------

const SOMEONE = "(?:manager|admin|owner|operator|boss|supervisor|someone|person|human|me)";
const AGREES = "(?:approv\\w+|agrees?|permission|sign[- ]?off|go[- ]ahead|signs off|says? (?:yes|ok|okay))";
const ADVICE = rx(
  `\\b${SOMEONE}(?:'s?|s'?)?\\s+(?:has\\s+|have\\s+)?(?:${AGREES}|(?:is|are|am)\\s+(?:ok|okay|happy|fine)\\s+with)\\b` +
    `|\\b(?:${AGREES})\\s+(?:from|by|of)\\s+(?:${A}|my\\s+)?${SOMEONE}\\b` +
    "|\\b(?:once|after|until|unless|before|when|if|wait for|get|with|without)\\s+(?:it'?s\\s+|it is\\s+|being\\s+)?(?:approved|approval|sign[- ]?off|permission)\\b",
);
const ASK_THEM = rx(`\\b(?:ask(?:ing)?|(?:check|checking|confirm) with|run (?:it|this) (?:by|past))\\s+(?:${A}|my\\s+)?${SOMEONE}\\b`);
const GUARDED = /\b(?:before|until|unless|once|first|without|only|over|above|more than)\b/i;

/** The part of a goal that asks for someone's yes: "only send it once a manager says yes". */
export function advice(said: string): string | null {
  const goal = said.replace(/ \(me: [^)]*\)$/, ""); // added by the grammar, so the agent knows who "me" is
  const m = ADVICE.exec(goal) ?? (GUARDED.test(goal) ? ASK_THEM.exec(goal) : null);
  if (!m) return null;
  const end = m.index + m[0].length;
  const start = Math.max(0, ...[...goal.slice(0, m.index).matchAll(PARTS)].map((j) => j.index + j[0].length));
  const stop = [...goal.slice(end).matchAll(PARTS)][0]?.index;
  return goal.slice(start, stop === undefined ? undefined : end + stop).trim().replace(/^(?:and|but|then)\s+/i, "");
}

/** Why an approval mentioned in a goal isn't one, and how to make it one. */
export function adviceOnly(goal: string): string {
  const kind = aboutMoney(goal);
  if (kind) return `This is only advice to the agent, and it doesn't stop for the person you name. A ${kind} always waits for a manager's yes. To change who, or from what amount, add a rule: ${USUAL[kind][0]("the owner")}.`;
  return "This is only advice to the agent: the run doesn't stop for anyone's yes. To make it stop, split the step: have the agent prepare the work, then 'get a manager's approval', then have it do the rest.";
}

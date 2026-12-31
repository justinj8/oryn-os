/**
 * The small phrases the workflow builder reads: times, amounts, conditions and messages. A port of
 * backend/oryn/builder/phrases.py, kept in the same order so the two can be read side by side.
 *
 * Nothing here guesses: a time without am or pm, or a message nobody wrote, comes back as a problem to show the person.
 */
import type { Cadence } from "./cadence";
import type { FlowStep } from "./flow";

export const at = (source: string, flags = "i") => new RegExp(`^(?:${source})`, flags);
const squash = (s: string) => s.trim().split(/\s+/).join(" ");
export const capital = (s: string) => s.slice(0, 1).toUpperCase() + s.slice(1);

// ---- numbers and durations -------------------------------------------------------------------------------------

const NUMBER_WORDS: Record<string, number> = { "a couple of": 2, a: 1, an: 1, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12 };
const UNITS: Record<string, number> = { minute: 60, min: 60, hour: 3600, hr: 3600, day: 86400, week: 604800 };
export const MAX_WAIT = 30 * 86400;
export const COUNT = `(?:\\d+|${Object.keys(NUMBER_WORDS).join("|")})`;
export const DURATION = `(?:half an hour|${COUNT}\\s+(?:minute|min|hour|hr|day|week)s?)`;
export const MONEY = "\\$?\\s?(\\d+(?:\\.\\d+)?)\\s?(k)?\\b";
const HOW_LONG = new RegExp(`^(${COUNT})\\s+(minute|min|hour|hr|day|week)s?$`, "i");

const count = (word: string) => NUMBER_WORDS[squash(word.toLowerCase())] ?? Number(word);
export function seconds(text: string): number {
  if (text.trim().toLowerCase() === "half an hour") return 1800;
  const m = HOW_LONG.exec(text.trim());
  return m ? count(m[1]) * UNITS[m[2].toLowerCase()] : 0;
}
export const money = (number: string, k?: string) => Number(number) * (k ? 1000 : 1);

// ---- timetables ------------------------------------------------------------------------------------------------

const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const DAY = "(?:mon|tues|wednes|thurs|fri|satur|sun)days?";
const AND = "(?:\\s*,\\s*(?:and\\s+)?|\\s+and\\s+|\\s*&\\s*|\\s+or\\s+)";
const DAY_LIST = at(`(?:on\\s+)?(?<days>${DAY}(?:${AND}(?:every\\s+|on\\s+)?${DAY})*)\\b`);
const CLOCK = "(?:noon|midnight|\\d{1,2}(?::\\d{2})?\\s*[ap]m|\\d{1,2}(?::\\d{2})?)\\b";
const TIMES = at(`(?:at|@)\\s+(?<times>${CLOCK}(?:${AND}(?:at\\s+)?${CLOCK})*)`);
const PART: Record<string, string> = { afternoon: "15:00", evening: "18:00", night: "21:00" };
/** What a bare hour means in each part of the day: "evening at 7" is 19:00. 24 is no hour at all. */
const HOURS: Record<string, (h: number) => number> = {
  morning: (h) => (h < 12 ? h : 24),
  afternoon: (h) => (h === 12 ? 12 : h < 8 ? h + 12 : 24),
  evening: (h) => (h > 3 && h < 12 ? h + 12 : 24),
  night: (h) => (h === 12 ? 0 : h < 6 ? h : h + 12),
};
const ORDINALS: Record<string, number> = { first: 1, second: 2, third: 3, fourth: 4, fifth: 5, tenth: 10, fifteenth: 15, twentieth: 20, last: -1 };
const NTH = `(?:\\d{1,2}(?:st|nd|rd|th)?|${Object.keys(ORDINALS).join("|")})`;
const NTH_LIST = at(`(?:on\\s+)?the\\s+(?<nth>${NTH}(?:${AND}(?:the\\s+)?${NTH})*)(?:\\s+day)?(?<of>\\s+of\\s+(?:the|every|each)\\s+month)?\\b`);
const all = (source: string, text: string) => text.match(new RegExp(source, "gi")) ?? [];

/** Words that were read but couldn't be used, and why. */
export type Problem = [words: string, reason: string];
export type Timetable = { cadence: Cadence; event: string; said: string; rest: string; problems: Problem[] };

/** "4pm" → "16:00". Null when it isn't a time, or could be morning or evening ("4", "4:30"). */
function clock(word: string, part: string): string | null {
  const w = word.toLowerCase().replace(/ /g, "");
  if (w === "noon" || w === "midnight") return w === "noon" ? "12:00" : "00:00";
  const half = /[ap]m$/.exec(w)?.[0];
  const [hour, minute] = (half ? w.slice(0, -2) : w).split(":");
  let h = Number(hour);
  const mm = Number(minute ?? 0);
  if (half) {
    if (h < 1 || h > 12) return null;
    h = (h % 12) + (half === "pm" ? 12 : 0);
  } else if (h >= 1 && h <= 12 && !hour.startsWith("0")) {
    if (HOURS[part]) h = HOURS[part](h);
    else if (!minute || h < 7) return null; // "9:30" is a time of day; "4:30" is nearly always in the afternoon
  }
  return h < 24 && mm < 60 ? `${String(h).padStart(2, "0")}:${String(mm).padStart(2, "0")}` : null;
}

/** "Every Tuesday and Thursday at 4pm, have …" → when it runs, and the words after it. */
export function timetable(text: string): Timetable | null {
  let s = text;
  let part = "";
  const problems: Problem[] = [];
  const take = (pattern: RegExp) => {
    const m = pattern.exec(s.trimStart());
    if (m) s = s.trimStart().slice(m[0].length);
    return m;
  };
  const readPart = () => {
    part = take(/^(?:(?:in the|at)\s+)?(morning|afternoon|evening|night)s?\b/i)?.[1].toLowerCase() ?? part;
  };

  let times = take(TIMES);
  let kind: Cadence["kind"] | null = null;
  let [days, nth]: number[][] = [[], []];
  let every: number | null = null;
  let unit = "hours";
  const readDays = () => {
    const m = take(DAY_LIST);
    if (m) days = [...new Set(all(DAY, m.groups!.days).map((d) => DAYS.indexOf(d.toLowerCase().replace(/s$/, ""))))].sort((a, b) => a - b);
    return !!m;
  };
  const readNth = (ofMonth: boolean) => {
    const before = s;
    const m = take(NTH_LIST);
    if (m && (m.groups!.of || !ofMonth)) {
      nth = all(NTH, m.groups!.nth).map((w) => ORDINALS[w.toLowerCase()] ?? Number(w.replace(/\D/g, "")));
      if (nth.every((d) => d === -1 || (d >= 1 && d <= 31))) return true;
    }
    s = before;
    return false;
  };

  let m: RegExpExecArray | null;
  let lead: RegExpExecArray | null;
  if ((m = take(/^(daily|weekly|monthly)\b/i))) kind = m[1].toLowerCase() as Cadence["kind"];
  else if (readNth(true)) kind = "monthly";
  else if ((lead = take(/^(every|each|on)\s+/i))) {
    if (readDays()) kind = "weekly";
    else if ((m = take(/^(weekday|weekend|business day|work ?day|working day)s?\b/i))) [kind, days] = ["daily", m[1].toLowerCase() === "weekend" ? [5, 6] : [0, 1, 2, 3, 4]];
    else if (lead[1].toLowerCase() === "on") return null;
    else if ((m = take(/^(day|morning|afternoon|evening|night)\b/i))) [kind, part] = ["daily", m[1].toLowerCase()];
    else if ((m = take(at(`(other|${COUNT})\\s+(minute|hour|day|week)s?\\b`)))) [kind, every, unit] = ["interval", m[1].toLowerCase() === "other" ? 2 : count(m[1]), `${m[2].toLowerCase()}s`];
    else if ((m = take(/^(minute|hour|week|month)\b/i))) {
      const word = m[1].toLowerCase();
      kind = word === "week" ? "weekly" : word === "month" ? "monthly" : "interval";
      if (kind === "interval") [every, unit] = [1, `${word}s`];
    }
  }
  if (!kind) return null;
  if (kind === "weekly" && !days.length) readDays();
  if (kind === "monthly" && !nth.length) readNth(false);
  readPart();
  if (!times) {
    times = take(TIMES);
    readPart();
  }
  if (every === 0) return null;
  let when = [PART[part] ?? (kind === "daily" ? "08:00" : "09:00")];
  if (times) {
    const [said, found] = [times[0].trim(), all(CLOCK, times.groups!.times).map((w) => clock(w, part))];
    if (kind === "interval") problems.push([said, "A repeat like this counts from when you save it, not from a set time."]);
    else if (found.includes(null)) problems.push([said, `I can't tell what time '${said}' means, so it runs at ${when[0]}. Say it like 'at 4pm' or 'at 16:00'.`]);
    else when = found as string[];
  }
  const cadence: Cadence =
    kind === "interval"
      ? { kind, every: every!, unit: unit as Cadence["unit"] }
      : kind === "weekly"
        ? { kind, weekdays: days.length ? days : [0], times: when }
        : kind === "monthly"
          ? { kind, days_of_month: nth.length ? nth : [1], times: when }
          : { kind, weekdays: days, times: when };
  return { cadence, event: `schedule.${kind}`, said: text.slice(0, text.length - s.length).replace(/^[ ,:]+|[ ,:]+$/g, ""), rest: s, problems };
}

// ---- conditions ------------------------------------------------------------------------------------------------

const SUBJECT = "(?:the\\s+|this\\s+)?(?:lead|customer|client|contact|deal|it|they|he|she)";
const BE = "(?<be>isn'?t|aren'?t|is not|are not|is|are)";
const QUALIFIED = new RegExp(`^${SUBJECT}\\s+(?:${BE}\\s+(?<un>un)?qualified|(?<verb>(?:do(?:es)?n'?t\\s+)?qualif(?:y|ies)))$`, "i");
const VIP = new RegExp(`^${SUBJECT}\\s+${BE}\\s+(?:a\\s+)?vip$`, "i");
const FIELD = "(?:(?:the|their|its|a)\\s+)?(?<field>budget|amount|invoice|bill|balance|total|deal value|deal size|deal|it)(?:'s)?";
const MORE = "over|above|more than|greater than|higher than|bigger than|exceeds|exceeding";
const LESS = "under|below|less than|lower than|smaller than";
const NUMERIC = new RegExp(`^${FIELD}\\s*(?:(?:is|was|of)\\s+)?(?:(?<op>${MORE}|${LESS}|at least|no less than|at most|no more than|up to)\\s+)?${MONEY}(?<plus>\\+|\\s+(?:or|and)\\s+(?:more|above|over|higher|up|less|under|below|lower))?$`, "i");
const BETWEEN = new RegExp(`^${FIELD}\\s+(?:is\\s+)?between\\s+${MONEY}\\s+and\\s+${MONEY}$`, "i");
const BARE_NUMERIC = at(`(?:is\\s+)?(?:${MORE}|${LESS}|at least|at most)\\s`);

/** A condition's expression and the word that names it. */
export type Cond = [expr: string, key: string];

function path(name: string, event: string | null): Cond | null {
  const word = name.toLowerCase();
  if (word === "budget") return ["trigger.budget_usd", "budget"];
  if (word.startsWith("deal")) return ["blackboard.deal_amount_usd", "deal"];
  if (["amount", "total", "balance", "bill", "invoice"].includes(word) || event === "invoice.overdue") return ["trigger.amount_usd", "amount"];
  return null; // "it" is only an amount when the workflow is about an invoice
}

function one(text: string, event: string | null): Cond | null {
  let m: RegExpExecArray | null;
  if ((m = QUALIFIED.exec(text))) {
    const said = (m.groups!.verb ?? m.groups!.be).toLowerCase();
    const no = !!m.groups!.un !== /n't| not|nt /.test(said);
    return [`blackboard.qualified == ${!no}`, "qualified"];
  }
  if ((m = VIP.exec(text))) return [`blackboard.vip ${/n't|not/i.test(m.groups!.be) ? "!=" : "=="} true`, "vip"];
  if ((m = BETWEEN.exec(text))) {
    const where = path(m.groups!.field, event);
    return where && [`${where[0]} >= ${money(m[2], m[3])} and ${where[0]} <= ${money(m[4], m[5])}`, where[1]];
  }
  if ((m = NUMERIC.exec(text))) {
    const where = path(m.groups!.field, event);
    const [plus, said] = [(m.groups!.plus ?? "").toLowerCase(), (m.groups!.op ?? "").toLowerCase()];
    if (!where || !!plus === !!said) return null; // "over $5 or more", or a bare number: which is it?
    let op = new RegExp(`^(?:${MORE})$`).test(said) ? ">" : "<";
    if (plus) op = /less|under|below|lower/.test(plus) ? "<=" : ">=";
    else if (said === "at least" || said === "no less than") op = ">=";
    else if (["at most", "no more than", "up to"].includes(said)) op = "<=";
    return [`${where[0]} ${op} ${money(m[3], m[4])}`, where[1]];
  }
  return null;
}

/** "the budget is over $5,000" → ["trigger.budget_usd > 5000", "budget"]. `event` starts the workflow. */
export function condition(raw: string, event: string | null): Cond | null {
  const text = squash(raw.replace(/\b(it|he|she)'s\b/gi, "$1 is").replace(/\b(they|you)'re\b/gi, "$1 are"));
  const whole = one(text, event);
  if (whole) return whole;
  const parts = text.split(/\s+(and|or)\s+/i);
  if (parts.length < 3) return null;
  let [out, key, subject] = ["", "", ""];
  for (const [i, said] of parts.entries()) {
    if (i % 2) {
      out += ` ${said.toLowerCase()} `;
      continue;
    }
    const part = BARE_NUMERIC.test(said) && subject ? `${subject} ${said}` : said; // "over $5,000 and under $10,000"
    const got = one(part, event);
    if (!got) return null;
    subject = at(FIELD).exec(part)?.[0] ?? subject;
    out += got[0];
    key ||= got[1];
  }
  return [out, key || "it"];
}

// ---- messages --------------------------------------------------------------------------------------------------

const PERSON = "(?:customer|client|lead|contact|caller|patient|homeowner|person|prospect)";
const CUSTOMER = `(?:them|him|her|(?:the|this|our)\\s+(?:new\\s+)?${PERSON})`;
const TEAM = "(?:the|a|an|our|all(?:\\s+the)?|every)\\s+(?<role>owner|admin|manager|operator)s?";
const ADDRESS = "(?<address>[^\\s@,]+@[^\\s@,]+\\.[a-z]{2,}|\\+\\d[\\d\\s().-]{6,}\\d)";
const WHO = `(?:(?<customer>${CUSTOMER})|${TEAM}|(?<me>me|myself)|${ADDRESS})(?![\\w'])`;
/** Someone a message can go to, by role or address. */
export const NAMED = new RegExp(`\\b(?:${CUSTOMER}|${TEAM}|${ADDRESS})(?![\\w'])`, "i");
const NOTIFY = /^(?<verb>send|e-?mail|text|sms|notify|tell|alert|let)\s+(?<rest>.+)$/i;
const WHO_FIRST = new RegExp(`^${WHO}\\s*(?<what>.*)$`, "i");
const WHO_LAST = new RegExp(`^(?<head>.*?)\\s*\\bto\\s+${WHO}(?<tail>.*)$`, "i");
const GROUP = /(?:^|\bto\s+)(?:(?:the|our|my|your)\s+(?:[\w-]+\s+){0,2}(?:team|staff|office|group|department|crew|boss)|every(?:one|body)|us)\b/i;
const WHEN = /\b(?:before|after|later|until|once|when|if|unless|tomorrow|tonight|today|next|at \d|within|minutes?|hours?|days?|weeks?|months?|morning|evening|every|only|except|during|while|weekdays?|weekends?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?)\b/i;
export const QUOTE = /«(\d+)»/;
const BY = /\s*\b(?:(?:by|via|in|as|with)\s+)?(?:an?\s+)?(?:e-?mail|text message|text|sms)\b/gi;
const TEAM_WORDS = /\b(?:summary|update|heads[- ]?up|recap|notification|notice|alert|details|know|note|about (?:it|this)|copy)\b/gi;
/** "how it went" */
const HOW = "how (?:it|things|everything|that|they|(?:the|their) \\w+)(?:'s|'re)?(?: (?:is|are|was|were|went|has been|have been))?(?: (?:going|doing|feeling))?";
/** "check in with them", "ask them how it went" */
export const CHECK_IN = new RegExp(`^(?:(?:check in|follow up|touch base)\\s+with\\s+(?<who>.+)|ask\\s+(?<them>${CUSTOMER})\\s+${HOW}(?<more>.*))$`, "i");
const READY_MADE: [template: string, words: string][] = [
  ["appointment_reminder", "appointment reminder|reminder (?:about|of|for) (?:the|their|an|your) (?:upcoming )?(?:appointment|visit|booking)"],
  ["payment_reminder", "(?:payment|invoice|billing|past[- ]due|overdue) reminder|reminder (?:to pay|(?:about|of|for) (?:the|their|an|your) (?:overdue |unpaid )?(?:invoice|payment|balance|bill))"],
  ["nurture", "nurture|nurturing|welcome|(?:helpful )?resources"],
  ["thank_you", "thank[- ]?you|thanks"],
  ["follow_up", `follow[- ]?ups?|check[- ]?in|ask(?:ing)? ${HOW}`],
];
const FILLER = /\b(?:a|an|the|our|your|their|my|this|quick|short|friendly|polite|nice|warm|gentle|kind|personal|another|second|final|one more|more|last|message|note|as well|too|again|about|for|with|of|to|please|now|immediately|right away|straight away)\b|[^\p{L}\p{N}_]+/giu;
const SAY_IT = "Use a nurture email, a follow up, an appointment reminder, a payment reminder or a thank you, or write it: 'text them saying …'.";

const nothing = (s: string) => !s.replace(FILLER, "");
const ONE_GROUP = "One message goes to one group. Give each its own: 'email the owner a summary'.";
const cannotTime = (words: string) => `I can't time a message by '${words}'. Put a wait before it: 'wait 2 days, then …'.`;

/** What a "text them …" clause means. `why` is set when it can't be sent as asked; `unknown`, when an agent might do it. */
export type Message = { step: Partial<FlowStep>; why?: string; extra?: string; unknown?: boolean };

/** A message in the person's own words. What stands around them, and would change it, is said. */
function written(step: Partial<FlowStep>, words: string, around: string[], known: boolean): Message {
  const [lead, after] = around.map((w) => squash(w.replace(BY, " ")).replace(/^[ ,.:]+|[ ,.:]+$/g, ""));
  const before = lead.replace(/\s*\b(?:saying|that|which|says)$/i, "");
  for (const part of [before, after]) {
    if (/^(?:and|or)\b/i.test(part)) return { step, why: ONE_GROUP };
    if (WHEN.test(part)) return { step, why: cannotTime(part) };
  }
  if (!known && !nothing(before)) return { step, why: `I can't tell who '${before}' is. Send it to the customer ('text them …'), to everyone with a role ('email the owner …') or to an address.` };
  const more = before.replace(/^(?:an?|another|the|our|your)\s.+|\bback\b/gi, ""); // "a booking confirmation"
  return { step: { ...step, message: words }, extra: [more, after].filter((w) => !nothing(w)).join(" ") || undefined };
}

/**
 * "text them a follow up", "email the owner a summary", "text them saying «0»". Null: not a message at all.
 * `me` is the address of the person writing; `booked` says an agent has booked something earlier.
 */
export function message(text: string, quotes: string[], me: string | null, event: string | null, booked: boolean): Message | null {
  const check = CHECK_IN.exec(text)?.groups;
  const m = NOTIFY.exec(check ? `send a follow up to ${check.who ?? check.them + check.more}` : text);
  if (!m) return null;
  const [verb, rest] = [m.groups!.verb.toLowerCase().replace("-", ""), m.groups!.rest];
  const first = WHO_FIRST.exec(rest);
  const who = (first ?? WHO_LAST.exec(rest))?.groups;
  let what = first ? first.groups!.what : who ? `${who.head} ${who.tail}` : rest;
  if (verb === "let") {
    if (!who || !/^know\b/i.test(what)) return null;
    what = what.slice(4);
  }
  if (!who && GROUP.test(rest)) return { step: {}, why: "I can send to the customer, to everyone with a role ('email the owner …'), or to an address." };
  const quote = QUOTE.exec(what);
  const around = quote ? [what.slice(0, quote.index), what.slice(quote.index + quote[0].length)] : [];
  const said = what.replace(/«\d+»/g, "");
  const channel = verb === "text" || verb === "sms" || (verb === "send" && /\b(?:text|sms)\b/i.test(said)) ? "sms" : "email";
  what = squash(said.replace(BY, " ")).replace(/^[ ,.]+|[ ,.]+$/g, "");
  const step: Partial<FlowStep> = { type: "notify", channel };
  let team = false;
  if (who?.role) [step.to, team] = [`role:${who.role.toLowerCase().replace("manager", "operator")}`, true];
  else if (who?.me) {
    if (!me) return { step, why: "Say which address: 'email sam@example.com …', or use a role: 'email the owner …'." };
    [step.to, team] = [me, true];
  } else if (who?.address) {
    [step.to, team] = [who.address, true];
    if (who.address.includes("@") !== (channel === "email")) return { step, why: "Text a phone number, or email an email address." };
  }
  const tells = ["notify", "tell", "alert", "let"].includes(verb);
  if (tells && !team) return { step, why: "Say whether to email or text them: 'text them saying …'." };
  if (quote) return written(step, quotes[Number(quote[1])], around, !!who);
  const that = tells && /^(?:that|when)\s+(.+)$/i.exec(what);
  if (that) return { step: { ...step, message: `${capital(that[1])}.` } };
  if (team) {
    if (/^(?:and|or|,)/i.test(what)) return { step, why: ONE_GROUP };
    if (nothing(what.replace(TEAM_WORDS, ""))) return { step: { ...step, template: "team_update" } };
    return { step, why: "I can send your team a summary of the run, or your own words: 'email the owner saying …'." };
  }
  if (nothing(what)) return { step, why: `Say what it should say. ${SAY_IT}` };
  for (const [template, words] of READY_MADE) {
    const found = new RegExp(`\\b(?:${words})\\b`, "i").exec(what);
    if (!found) continue;
    const [before, after] = [what.slice(0, found.index).trim(), what.slice(found.index + found[0].length).trim()];
    const extra = [after, before].find((x) => !nothing(x));
    if (extra && WHEN.test(extra)) return { step, why: cannotTime(extra) };
    return { step: { ...step, template }, extra };
  }
  if (/^(?:an?\s+)?(?:\w+\s+)?reminder$/i.test(what) && (booked || event === "invoice.overdue")) return { step: { ...step, template: event === "invoice.overdue" ? "payment_reminder" : "appointment_reminder" } };
  if (new RegExp(TEAM_WORDS.source, "i").test(what)) return { step, why: "A summary is for your team. Say who gets it: 'email the owner a summary'." };
  return { step, why: `There's no ready-made message for that. ${SAY_IT}`, unknown: true };
}

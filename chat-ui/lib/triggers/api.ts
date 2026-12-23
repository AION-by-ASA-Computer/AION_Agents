/**
 * Device triggers ("When something happens" on the Automazioni page): every
 * shape exchanged with `/v1/me/device-triggers*` and the calls themselves.
 * Kept in one file so that it is easy to align with the backend
 * (`src/api/v1/me_device_triggers.py`, `src/devices/triggers/`). No React and
 * no path aliases, so it runs under `node --test`.
 */

export type TriggerKind =
  | "motion_started"
  | "motion_ended"
  | "person_entered"
  | "person_left"
  | "person_stays"
  | "object_detected"
  | "pose"
  | "gesture"
  | "described"
  | "speech_started"
  | "sound_detected"
  | "sensor_threshold"
  | "button"
  | "device_offline"
  | "device_online";

/** Whether this port can use a kind of trigger, and what is missing if not. */
export type Availability =
  | "ready"
  | "needs_approval"
  | "needs_station"
  | "needs_vision_model"
  | "needs_node_model"
  | "needs_node"
  | "not_supported";

/** What stands between a port and something it could do. */
export type State = {
  availability: Availability;
  /** Stable code of why, e.g. `device_asks_before_photos`. */
  reason?: string | null;
  /** What fixes it, e.g. `grant_on_create` (saving does) or `ask_admin`. */
  action?: string | null;
};

export type CatalogueItem = State & {
  id: TriggerKind;
  port_kinds: string[];
  params_schema?: unknown;
  /** Works again when the phone is back in station mode. */
  resting?: boolean;
  /** Object, sound or gesture labels this device can report. */
  labels?: string[];
};

export type Catalogue = {
  items: CatalogueItem[];
  /** Whether a picture can be taken and read with nobody there (the optional check). */
  check?: State;
};

export type TriggerParams = {
  min_confidence?: number;
  minutes?: number;
  labels?: string[];
  states?: string[];
  text?: string;
  after?: "motion_started" | "motion_ended" | "person_entered";
  sensor?: string;
  state?: string;
  gesture?: string;
  model?: string;
};

/** Days 1 (Monday) to 7; `from` after `to` crosses midnight. `null` = always. */
export type TriggerSchedule = { days: number[]; from: string; to: string; tz: string };

export type Delivery = { chat: boolean; telegram: boolean; email: boolean };

export type SessionMode = "daily" | "new" | "fixed";

/** How long the agent thinks before it acts; `null` = as the agent is set. */
export type Reasoning = "off" | "low" | "medium" | "high";

/** One of the things that start the automation. */
export type TriggerEvent = { kind: TriggerKind; params: TriggerParams };

export type TriggerInput = {
  name: string;
  agent_slug: string;
  port: string;
  /** Any of them starts it. */
  events: TriggerEvent[];
  schedule: TriggerSchedule | null;
  check_text: string | null;
  /** Look again while the person or the movement is there. */
  keep_looking: boolean;
  instructions: string;
  deliver: Delivery;
  session_mode: SessionMode;
  cooldown_sec: number;
  max_runs_per_hour: number;
  may_speak: boolean;
  reasoning: Reasoning | null;
  /** "Allow my own device to report this", after the form said so. */
  grant_events?: boolean;
};

export type RunOutcome =
  | "running"
  | "ran"
  | "filtered"
  | "out_of_hours"
  | "cooldown"
  | "quota"
  | "merged"
  | "stale"
  | "check_no"
  | "check_failed"
  | "denied"
  | "failed";

export type TriggerRun = {
  id: string;
  /** `running` (with no `finished_at`) while it goes on. */
  outcome: RunOutcome | null;
  reason?: string | null;
  merged_count?: number;
  /** How many pictures were looked at before this outcome. */
  look_count?: number;
  check_answer?: string | { answer?: string; reason?: string } | null;
  conversation_id?: string | null;
  error?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  test?: boolean;
};

export type Trigger = TriggerInput & {
  id: string;
  enabled: boolean;
  pause_reason?: string | null;
  created_at?: string;
  updated_at?: string;
  last_run?: TriggerRun | null;
  /** The device now behind the port; `null` when nothing is connected. */
  device?: { name: string; online: boolean } | null;
};

/** An agent with the ports an event can come from, the company's included. */
export type TriggerAgent = {
  slug: string;
  name: string;
  ports: {
    name: string;
    kind: string;
    provided_by: "user" | "company";
    /** The device behind the port; `null` when nothing is connected. */
    connected: { device_name: string; online: boolean } | null;
  }[];
};

/** Refusal of the backend; `code` mirrors `detail.code`. */
export class TriggerError extends Error {
  status: number;
  code: string;
  /** Of `trigger_unavailable`: what the port is missing. */
  reason?: string;
  constructor(status: number, code: string, message?: string, reason?: string) {
    super(message || code);
    this.name = "TriggerError";
    this.status = status;
    this.code = code;
    this.reason = reason;
  }
}

/** Answer of the "with AI" mode: a draft to review, or a question (`draft` null). */
export type AiDraft =
  | { type: "event"; message: string; draft: TriggerInput }
  | { type: "time"; message: string; draft: TimeDraft }
  | { type: null; message: string; draft: null };

/** An automation at a time, as its own form takes it. */
export type TimeDraft = {
  name: string;
  profile_slug: string;
  cron_expression: string;
  timezone: string;
  prompt: string;
  session_mode: "fixed" | "new";
};

type Config = { base: string; headers: Record<string, string>; fetchImpl?: typeof fetch };

export function createTriggersApi({ base, headers, fetchImpl }: Config) {
  async function call<T>(method: string, path: string, body?: unknown, root = "device-triggers"): Promise<T> {
    let response: Response;
    try {
      response = await (fetchImpl ?? fetch)(`${base}/v1/me/${root}${path}`, {
        method,
        headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new TriggerError(0, "network_error");
    }
    if (!response.ok) {
      const detail = ((await response.json().catch(() => null)) as { detail?: unknown } | null)?.detail;
      const { code, message, reason } = (typeof detail === "object" && detail ? detail : {}) as { code?: string; message?: string; reason?: string };
      throw new TriggerError(response.status, code ?? `http_${response.status}`, message ?? (typeof detail === "string" ? detail : undefined), reason);
    }
    return (response.status === 204 ? undefined : await response.json()) as T;
  }
  const one = (id: string) => `/${encodeURIComponent(id)}`;
  return {
    /** Nothing is saved: the answer fills the form. */
    draft: (body: { text: string; language: string; timezone: string; current?: TriggerInput }) => call<AiDraft>("POST", "/draft", body, "automations"),
    catalogue: (agent: string, port: string) =>
      call<Catalogue>("GET", `/catalogue?agent=${encodeURIComponent(agent)}&port=${encodeURIComponent(port)}`),
    ports: async () => (await call<{ items: TriggerAgent[] }>("GET", "/ports")).items,
    list: async () => (await call<{ items: Trigger[] }>("GET", "")).items,
    create: (input: TriggerInput) => call<Trigger>("POST", "", input),
    update: (id: string, input: Partial<TriggerInput>) => call<Trigger>("PATCH", one(id), input),
    remove: (id: string) => call<void>("DELETE", one(id)),
    setEnabled: (id: string, enabled: boolean) => call<unknown>("POST", `${one(id)}/${enabled ? "enable" : "disable"}`),
    test: (id: string) => call<unknown>("POST", `${one(id)}/test`),
    runs: async (id: string, limit = 20) => (await call<{ items: TriggerRun[] }>("GET", `${one(id)}/runs?limit=${limit}`)).items,
  };
}

export type TriggersApi = ReturnType<typeof createTriggersApi>;

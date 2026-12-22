"use client";

/**
 * "This agent can use your phone", in one go. With a phone already paired it is
 * a single tap; otherwise: scan the QR code (which tells the phone what to
 * switch on), type the number shown on the phone, and the parts the agent needs
 * are approved and connected in the same submit. Opened from the chat and from
 * the Devices page.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Loader2, Smartphone, Plus } from "lucide-react";

import { EngineChoice } from "@/components/devices/EngineChoice";
import { PairingQr } from "@/components/devices/PairDialog";
import { PortRows } from "@/components/devices/PortRows";
import { Dialog, Field, inputCls, Note, outlineBtn, solidBtn } from "@/components/settings/ui";
import { type ChildDevice, DeviceApiError, type DeviceKind, type DeviceNode, type DevicesApi, type PairingCode } from "@/lib/devices/api";
import { bothPort, choices, connectCalls, hasChoice, propose, type Choice } from "@/lib/devices/mapping";
import { speechKind } from "@/lib/devices/speech";
import { confirmationDigits, errorKey, newPendingNode } from "@/lib/devices/model";
import { missingKinds, pairLinkWithWant, unavailableKey, usableNodes, type AgentPhone } from "@/lib/devices/setup";
import { useT } from "@/lib/i18n/use-t";

const POLL_MS = 2000;

type Step =
  | { kind: "loading" }
  | { kind: "choose"; nodes: DeviceNode[] }
  | { kind: "pair"; pairing: PairingCode; known: ReadonlySet<string> }
  | { kind: "number"; node: DeviceNode }
  | { kind: "assign"; node: string; choices: Choice[]; picked: Record<string, string> }
  | { kind: "done"; node: string; missing: DeviceKind[] };

export function ConnectDialog({
  api,
  target,
  onClose,
  onChanged,
}: {
  api: DevicesApi;
  target: AgentPhone;
  onClose: () => void;
  /** Something was paired or connected: the caller reloads. */
  onChanged: () => void;
}) {
  const t = useT();
  const { agent, wanted } = target;
  const [step, setStep] = useState<Step>({ kind: "loading" });
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** What was wanted when the dialog opened; a reload of the caller must not change it midway. */
  const [asked] = useState(wanted);
  const started = useRef(false);

  const fail = useCallback(
    (cause: unknown) => setError(t(errorKey(cause instanceof DeviceApiError ? cause.code : "generic"))),
    [t],
  );

  /** Runs a step, showing its refusal in the dialog. */
  const run = useCallback(
    async (work: () => Promise<void>) => {
      setBusy(true);
      setError(null);
      try {
        await work();
      } catch (cause) {
        fail(cause);
      } finally {
        setBusy(false);
      }
    },
    [fail],
  );

  const startPairing = useCallback(
    (nodes: DeviceNode[]) =>
      run(async () => {
        const pairing = await api.createPairingCode();
        setStep({
          kind: "pair",
          pairing: { ...pairing, pair_url: pairLinkWithWant(pairing.pair_url, asked) },
          known: new Set(nodes.map((n) => n.id)),
        });
      }),
    [api, run, asked],
  );

  // A phone already paired is offered first; with none, the QR code comes at once.
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void run(async () => {
      const { items } = await api.list();
      const nodes = usableNodes(items, asked);
      if (nodes.length) setStep({ kind: "choose", nodes });
      else await startPairing(items);
    });
  }, [api, run, startPairing, asked]);

  // While the QR is on screen, look for the phone that scans it.
  const known = step.kind === "pair" ? step.known : null;
  useEffect(() => {
    if (!known) return;
    const timer = window.setInterval(() => {
      void api
        .list()
        .then(({ items }) => {
          const node = newPendingNode(items, known);
          if (node) setStep({ kind: "number", node });
        })
        .catch(() => {});
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [api, known]);

  const [speech, setSpeech] = useState<ChildDevice[]>([]);

  /** The ports of this dialog still to connect. */
  const unbound = agent.ports.filter((p) => !p.connected && asked.includes(p.kind));

  const send = async (node: string, picked: Record<string, string>, available: Choice[] = []) => {
    // "Both" is sent as a camera plus the port's name in `both`.
    const calls = connectCalls(unbound, picked, available, bothPort(agent));
    const body = calls.find((c) => c.node === node);
    const named = !!body;
    // With nothing to pick, the server is asked anyway: it says what is missing.
    const result = await api.connect(node, { agent: agent.slug, ...(body ? { ports: body.ports, both: body.both } : {}) });
    const ports = body?.ports ?? {};
    onChanged();
    const left = [...result.missing, ...(named ? unbound.filter((p) => !ports[p.name]).map((p) => p.name) : [])];
    // The parts whose speech engine can be chosen, among the kinds this agent uses.
    const { items } = await api.list().catch(() => ({ items: [] as DeviceNode[] }));
    const speech = (items.find((n) => n.id === node)?.children ?? []).filter(
      (c) => c.approval_state === "approved" && speechKind(c) && agent.ports.some((p) => p.kind === c.class),
    );
    setSpeech(speech);
    setStep({ kind: "done", node, missing: missingKinds(agent, left) });
  };

  /** Connects at once when there is nothing to choose; otherwise shows the proposal first. */
  const connect = async (node: { id: string }) => {
    const { items } = await api.list();
    const available = choices(items.filter((n) => n.id === node.id));
    const picked = propose(unbound, available);
    if (hasChoice(unbound, available)) setStep({ kind: "assign", node: node.id, choices: available, picked });
    else await send(node.id, picked, available);
  };

  /** Approval and connection in the same submit; an approval already done is not repeated. */
  const confirm = (node: DeviceNode) =>
    run(async () => {
      try {
        await api.approveNode(node.id, { confirmation_code: code });
      } catch (cause) {
        if (!(cause instanceof DeviceApiError && cause.code === "not_pending")) throw cause;
      }
      await connect(node);
    });

  const names = (kinds: DeviceKind[]) => kinds.map((k) => t(`devicesPage.setup.kind.${k}`)).join(", ");

  return (
    <div className="settings-scope">
      <Dialog
        title={t("devicesPage.setup.title", { agent: agent.name })}
        description={step.kind === "done" ? undefined : t("devicesPage.setup.needs", { parts: names(asked) })}
        closeLabel={t("btn.close")}
        onClose={onClose}
      >
        <div className="mt-3 space-y-4 text-sm">
          {target.unavailable.map((kind) => (
            <Note key={kind} tone="warn">
              {t(unavailableKey(kind))}
            </Note>
          ))}

          {step.kind === "loading" ? (
            <p role="status" className="flex items-center justify-center gap-2 py-4 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              {t("devicesPage.loading")}
            </p>
          ) : null}

          {step.kind === "choose" ? (
            <div className="flex flex-col gap-2">
              {step.nodes.map((node) => (
                <button
                  key={node.id}
                  type="button"
                  className={`${solidBtn} h-auto min-h-11 justify-center py-2`}
                  disabled={busy}
                  onClick={() => void run(() => connect(node))}
                >
                  <Smartphone className="h-4 w-4 shrink-0" aria-hidden />
                  <span className="break-words">{t("devicesPage.setup.use", { device: node.name })}</span>
                </button>
              ))}
              <button
                type="button"
                className={`${outlineBtn} h-auto min-h-11 justify-center py-2`}
                disabled={busy}
                onClick={() => void api.list().then(({ items }) => startPairing(items), fail)}
              >
                <Plus className="h-4 w-4 shrink-0" aria-hidden />
                {t("devicesPage.setup.another")}
              </button>
            </div>
          ) : null}

          {step.kind === "pair" ? (
            <PairingQr pairing={step.pairing} busy={busy} onNewCode={() => void api.list().then(({ items }) => startPairing(items), fail)} />
          ) : null}

          {step.kind === "number" ? (
            <form
              className="space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                void confirm(step.node);
              }}
            >
              {/* The number is read on the phone: it is never shown on this screen. */}
              <Field label={t("devicesPage.confirm.label")} hint={t("devicesPage.confirm.hint")}>
                <input
                  autoFocus
                  className={`${inputCls} max-w-48 font-mono tracking-[0.3em]`}
                  value={code}
                  onChange={(e) => setCode(confirmationDigits(e.target.value))}
                  inputMode="numeric"
                  autoComplete="off"
                />
              </Field>
              <button type="submit" className={solidBtn} disabled={busy || code.length !== 6}>
                {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
                {t("devicesPage.setup.confirm")}
              </button>
            </form>
          ) : null}

          {step.kind === "assign" ? (
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                void run(() => send(step.node, step.picked, step.choices));
              }}
            >
              <PortRows
                ports={unbound}
                single={bothPort(agent)}
                choices={step.choices}
                picked={step.picked}
                disabled={busy}
                onPick={(port, device) => setStep({ ...step, picked: { ...step.picked, [port]: device } })}
              />
              <button type="submit" className={solidBtn} disabled={busy || !Object.values(step.picked).some(Boolean)}>
                {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
                {t("devicesPage.setup.connect")}
              </button>
            </form>
          ) : null}

          {step.kind === "done" ? (
            step.missing.length ? (
              <div className="space-y-3">
                <Note tone="warn">{t("devicesPage.setup.missing", { parts: names(step.missing) })}</Note>
                <button
                  type="button"
                  className={outlineBtn}
                  disabled={busy}
                  onClick={() => void run(() => connect({ id: step.node }))}
                >
                  {t("devicesPage.setup.retry")}
                </button>
              </div>
            ) : (
              <div role="status" className="space-y-2 py-2 text-center">
                <CheckCircle2 className="mx-auto h-10 w-10 text-success" aria-hidden />
                <p className="text-lg font-semibold">{t("devicesPage.setup.ready")}</p>
                <p className="text-muted-foreground">{t("devicesPage.setup.ready_hint")}</p>
                {speech.length ? (
                  <div className="space-y-3 pb-2 text-left empty:hidden">
                    {speech.map((child) => (
                      <EngineChoice key={child.id} api={api} node={step.node} child={child} disabled={busy} />
                    ))}
                  </div>
                ) : null}
                <button type="button" className={solidBtn} onClick={onClose}>
                  {t("btn.close")}
                </button>
              </div>
            )
          ) : null}

          {error ? <Note tone="error">{error}</Note> : null}
        </div>
      </Dialog>
    </div>
  );
}

"use client";

/**
 * "Agents that can use your phone": for each, every port with the device it
 * uses, a proposal already filled in for the empty ones, and one button to
 * confirm. The names of the ports are chosen by whoever set up the agent.
 */

import { useState } from "react";
import { Unplug } from "lucide-react";

import { PortRows } from "@/components/devices/PortRows";
import { Badge, Group, Note, outlineBtn, Row, RowList, solidBtn } from "@/components/settings/ui";
import type { DeviceNode } from "@/lib/devices/api";
import { bothPort, choices as choicesOf, currentPick, propose, sharedDevices, type Choice } from "@/lib/devices/mapping";
import { PHONE_KINDS, unavailableKey, type AgentPhone } from "@/lib/devices/setup";
import { useT } from "@/lib/i18n/use-t";

type Handlers = {
  /** No device to pick from yet: pair a phone. */
  onConnect: (target: AgentPhone) => void;
  onDisconnect: (agent: string, port: string) => void;
  /** Connects the ports whose pick differs from what they use now. */
  onApply: (target: AgentPhone, picked: Record<string, string>) => Promise<unknown>;
};

export function AgentsSection({
  agents,
  nodes,
  busy,
  canChange,
  ...handlers
}: { agents: AgentPhone[]; nodes: DeviceNode[]; busy: boolean; canChange: boolean } & Handlers) {
  const t = useT();
  const choices = choicesOf(nodes);
  return (
    <Group title={t("devicesPage.setup.section_title")} description={t("devicesPage.setup.section_description")}>
      {agents.length === 0 ? (
        <p className="px-5 py-4 text-sm text-muted-foreground">{t("devicesPage.setup.section_empty")}</p>
      ) : (
        <RowList>
          {agents.map((target) => (
            <Row
              key={target.agent.slug}
              label={
                <span className="flex flex-wrap items-center gap-2">
                  <span className="break-words">{target.agent.name}</span>
                  {!target.wanted.length && !target.unavailable.length ? (
                    <Badge tone="success">{t("devicesPage.setup.ready")}</Badge>
                  ) : null}
                </span>
              }
              stack
            >
              <AgentPorts
                target={target}
                choices={choices}
                disabled={!canChange || busy}
                {...handlers}
              />
            </Row>
          ))}
        </RowList>
      )}
    </Group>
  );
}

function AgentPorts({
  target,
  choices,
  disabled,
  onConnect,
  onDisconnect,
  onApply,
}: { target: AgentPhone; choices: Choice[]; disabled: boolean } & Handlers) {
  const t = useT();
  const { agent, unavailable } = target;
  /** What the person picked and has not confirmed yet, by port. */
  const [edited, setEdited] = useState<Record<string, string>>({});

  const ports = agent.ports.filter(
    (p) => p.connected || (PHONE_KINDS.includes(p.kind) && target.wanted.includes(p.kind)),
  );
  const picked: Record<string, string> = { ...propose(ports, choices), ...edited };
  const changed = ports.filter((p) => picked[p.name] && picked[p.name] !== currentPick(p));
  // Nothing paired that could serve any empty port: the phone has to be added first.
  const needsPhone = ports.some((p) => !p.connected) && !ports.some((p) => !p.connected && choices.some((c) => c.kind === p.kind));
  return (
    <div className="w-full space-y-3">
      <PortRows
        ports={ports}
        single={bothPort(agent)}
        choices={choices}
        picked={picked}
        disabled={disabled}
        onPick={(port, device) => setEdited((now) => ({ ...now, [port]: device }))}
        actions={(port) => {
          return port.connected ? (
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={port.connected.online ? "success" : "neutral"}>
                {t(port.connected.online ? "devicesPage.status.online" : "devicesPage.status.offline")}
              </Badge>
              <button
                type="button"
                className={`${outlineBtn} ml-auto`}
                disabled={disabled}
                onClick={() => {
                  // An empty pick keeps the proposal from filling the port again by itself.
                  setEdited((now) => ({ ...now, [port.name]: "" }));
                  onDisconnect(agent.slug, port.name);
                }}
                aria-label={`${t("devicesPage.ports.disconnect")}: ${agent.name}, ${port.name}`}
              >
                <Unplug className="h-3.5 w-3.5" aria-hidden />
                {t("devicesPage.ports.disconnect")}
              </button>
            </div>
          ) : null;
        }}
      />

      {sharedDevices(agent).map((names) => (
        <Note key={names.join()} tone="warn">
          {t("devicesPage.setup.map.same", { ports: names.join(", ") })}
        </Note>
      ))}
      {unavailable.map((kind) => (
        <Note key={kind} tone="warn">
          {t(unavailableKey(kind))}
        </Note>
      ))}

      {needsPhone ? (
        <button
          type="button"
          className={solidBtn}
          disabled={disabled}
          onClick={() => onConnect(target)}
          aria-label={`${t("devicesPage.setup.connect")}: ${agent.name}`}
        >
          {t("devicesPage.setup.connect")}
        </button>
      ) : changed.length ? (
        <button
          type="button"
          className={solidBtn}
          disabled={disabled}
          onClick={() => void onApply(target, picked).then(() => setEdited({}))}
          aria-label={`${t(changed.some((p) => !p.connected) ? "devicesPage.setup.connect" : "btn.save")}: ${agent.name}`}
        >
          {t(changed.some((p) => !p.connected) ? "devicesPage.setup.connect" : "btn.save")}
        </button>
      ) : null}
    </div>
  );
}

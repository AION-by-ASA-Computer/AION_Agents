"use client";

/**
 * "Agents that can use your phone": for each, what is connected and one button
 * to connect the rest. The names of the connections are chosen by whoever set up
 * the agent, never typed here.
 */

import { Unplug } from "lucide-react";

import { Badge, Group, Note, outlineBtn, Row, RowList, solidBtn } from "@/components/settings/ui";
import { unavailableKey, type AgentPhone } from "@/lib/devices/setup";
import { useT } from "@/lib/i18n/use-t";

export function AgentsSection({
  agents,
  busy,
  canChange,
  onConnect,
  onDisconnect,
}: {
  agents: AgentPhone[];
  busy: boolean;
  canChange: boolean;
  onConnect: (target: AgentPhone) => void;
  onDisconnect: (agent: string, port: string) => void;
}) {
  const t = useT();
  return (
    <Group title={t("devicesPage.setup.section_title")} description={t("devicesPage.setup.section_description")}>
      {agents.length === 0 ? (
        <p className="px-5 py-4 text-sm text-muted-foreground">{t("devicesPage.setup.section_empty")}</p>
      ) : (
        <RowList>
          {agents.map((target) => {
            const { agent, wanted, unavailable } = target;
            const connected = agent.ports.filter((p) => p.connected);
            return (
              <Row
                key={agent.slug}
                label={
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="break-words">{agent.name}</span>
                    {!wanted.length && !unavailable.length ? (
                      <Badge tone="success">{t("devicesPage.setup.ready")}</Badge>
                    ) : null}
                  </span>
                }
                description={
                  wanted.length
                    ? t("devicesPage.setup.needs", { parts: wanted.map((k) => t(`devicesPage.setup.kind.${k}`)).join(", ") })
                    : undefined
                }
                stack
              >
                <div className="w-full space-y-2">
                  {connected.map((port) => (
                    <div key={port.name} className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="min-w-0 break-words">
                        {t(`devicesPage.setup.kind.${port.kind}`)}
                        {port.connected ? ` · ${port.connected.device_name}` : ""}
                      </span>
                      <Badge tone={port.connected?.online ? "success" : "neutral"}>
                        {t(port.connected?.online ? "devicesPage.status.online" : "devicesPage.status.offline")}
                      </Badge>
                      <button
                        type="button"
                        className={`${outlineBtn} ml-auto`}
                        disabled={busy}
                        onClick={() => onDisconnect(agent.slug, port.name)}
                        aria-label={`${t("devicesPage.ports.disconnect")}: ${agent.name}, ${t(`devicesPage.setup.kind.${port.kind}`)}`}
                      >
                        <Unplug className="h-3.5 w-3.5" aria-hidden />
                        {t("devicesPage.ports.disconnect")}
                      </button>
                    </div>
                  ))}
                  {unavailable.map((kind) => (
                    <Note key={kind} tone="warn">
                      {t(unavailableKey(kind))}
                    </Note>
                  ))}
                  {wanted.length ? (
                    <button
                      type="button"
                      className={solidBtn}
                      disabled={!canChange || busy}
                      onClick={() => onConnect(target)}
                      aria-label={`${t("devicesPage.setup.connect")}: ${agent.name}`}
                    >
                      {t("devicesPage.setup.connect")}
                    </button>
                  ) : null}
                </div>
              </Row>
            );
          })}
        </RowList>
      )}
    </Group>
  );
}

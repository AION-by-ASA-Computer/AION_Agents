"use client";

/**
 * "Agents that can use your phone": for each, what is connected and one button
 * to connect the rest. The names of the connections are chosen by whoever set up
 * the agent, never typed here.
 */

import { Eye, Plus, Unplug } from "lucide-react";

import { Badge, Group, Note, outlineBtn, Row, RowList, solidBtn } from "@/components/settings/ui";
import type { ChildDevice, DeviceNode } from "@/lib/devices/api";
import { canAllowWatching, phoneCameras, unavailableKey, type AgentPhone, type PhoneCameras } from "@/lib/devices/setup";
import { useT } from "@/lib/i18n/use-t";

export function AgentsSection({
  agents,
  nodes,
  busy,
  canChange,
  onConnect,
  onDisconnect,
  onAllowCamera,
}: {
  agents: AgentPhone[];
  nodes: DeviceNode[];
  busy: boolean;
  canChange: boolean;
  onConnect: (target: AgentPhone) => void;
  onDisconnect: (agent: string, port: string) => void;
  onAllowCamera: (node: string, child: ChildDevice) => void;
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
            const phone = phoneCameras(agent, nodes);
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
                  {phone ? <Cameras phone={phone} disabled={!canChange || busy} onAllow={onAllowCamera} /> : null}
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

/** Which of the phone's two cameras the agent can look through, and what to do about the other. */
function Cameras({
  phone,
  disabled,
  onAllow,
}: {
  phone: PhoneCameras;
  disabled: boolean;
  onAllow: (node: string, child: ChildDevice) => void;
}) {
  const t = useT();
  const name = (facing: "front" | "back") => t(`devicesPage.setup.camera.${facing}`);
  return (
    <div className="space-y-2 text-sm">
      {phone.cameras
        .filter(({ child, status }) => status === "ready" && canAllowWatching(child))
        .map(({ child, facing }) => (
          <button
            key={`watch-${child.id}`}
            type="button"
            className={outlineBtn}
            disabled={disabled}
            onClick={() => onAllow(phone.node, child)}
          >
            <Eye className="h-3.5 w-3.5" aria-hidden />
            {t(`devicesPage.setup.camera.watch_${facing}`)}
          </button>
        ))}
      {phone.cameras.map(({ child, facing, status }) =>
        status === "add" ? (
          <button
            key={child.id}
            type="button"
            className={outlineBtn}
            disabled={disabled}
            onClick={() => onAllow(phone.node, child)}
          >
            <Plus className="h-3.5 w-3.5" aria-hidden />
            {t(`devicesPage.setup.camera.add_${facing}`)}
          </button>
        ) : (
          <p key={child.id} className="break-words text-muted-foreground">
            {t(`devicesPage.setup.camera.${status}`, { camera: name(facing) })}
          </p>
        ),
      )}
      {phone.absent.map((facing) => (
        <p key={facing} className="break-words text-muted-foreground">
          {t("devicesPage.setup.camera.absent", { camera: name(facing) })}
        </p>
      ))}
    </div>
  );
}

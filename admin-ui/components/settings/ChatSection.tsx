"use client";

/**
 * Settings -> Chat: options of the chat interface for every user. Today only the
 * "What's new" modal shown after an update (`AION_CHAT_WHATS_NEW`, on unless
 * "0"). Saved through the page bar; applies without restarting the backend.
 */

import { Group, SectionHead, ToggleList, ToggleRow } from "./ui";
import { K, type SectionCtx } from "./types";

const c = `${K}.chat`;
const KEY = "AION_CHAT_WHATS_NEW";

export function ChatSection({ t, settings, set }: SectionCtx) {
  return (
    <>
      <SectionHead title={t(`${c}.title`)} description={t(`${c}.description`)} />
      <Group title={t(`${c}.group`)}>
        <ToggleList>
          <ToggleRow
            label={t(`${c}.whats_new`)}
            description={t(`${c}.whats_new_hint`)}
            checked={(settings[KEY] ?? "") !== "0"}
            onChange={(v) => set(KEY, v ? "1" : "0")}
          />
        </ToggleList>
      </Group>
    </>
  );
}

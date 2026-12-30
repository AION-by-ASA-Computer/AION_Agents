"use client";

import { Group, SectionHead, ToggleList, ToggleRow } from "./ui";
import { K, type SectionCtx } from "./types";

const m = `${K}.memory`;

/**
 * Settings section "Memory": long-term memory toggles only.
 *
 * The embedding endpoint shared by memory and datasets now lives in
 * "Search models" (`SearchModelsSection.tsx`) so it is configured in one place
 * with the reindexing advice.
 */
export function MemorySection({ t, settings, set }: SectionCtx) {
  const tog = (key: string) => (v: boolean) => set(key, v ? "1" : "0");

  return (
    <div className="flex flex-col gap-5">
      <SectionHead title={t(`${m}.title`)} description={t(`${m}.description`)} />

      <Group>
        <ToggleList>
          <ToggleRow label={t(`${m}.retrieval`)} description={t(`${m}.retrieval_hint`)} checked={settings.AION_LTM_RETRIEVAL === "1"} onChange={tog("AION_LTM_RETRIEVAL")} />
          <ToggleRow label={t(`${m}.extract`)} description={t(`${m}.extract_hint`)} checked={settings.AION_LTM_EXTRACT === "1"} onChange={tog("AION_LTM_EXTRACT")} />
        </ToggleList>
      </Group>
    </div>
  );
}

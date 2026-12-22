/**
 * Speech engine catalogue (`/admin/speech/engines`): the row shape and the
 * hook that loads it. Used by the device dialogs, the port list and
 * Settings → Audio.
 */

import { useCallback, useEffect, useState } from "react";
import { adminCall } from "@/components/devices/shared";

export type EngineKind = "stt" | "tts";

export interface Engine {
  id: string;
  kind: EngineKind;
  name: string;
  base_url: string;
  /** The key itself is write-only. */
  has_key: boolean;
  model: string;
  voice: string;
  speed: number | null;
  language: string;
  timeout: number;
  available_to_users: boolean;
  enabled: boolean;
  /** Devices that chose it. */
  devices: number;
}

interface Catalogue {
  items: Engine[];
  defaults: Record<EngineKind, { name: string }>;
}

/** The engines of one kind, the default's name, and a way to read them again. */
export function useEngines(kind: EngineKind) {
  const [data, setData] = useState<Catalogue | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void adminCall<Catalogue>(`/admin/speech/engines?kind=${kind}`).then((out) => {
      if (!cancelled && "data" in out) setData(out.data);
    });
    return () => {
      cancelled = true;
    };
  }, [kind, version]);

  return { engines: data?.items ?? [], defaultName: data?.defaults[kind].name ?? "", reload };
}

"use client";

/**
 * Wires "Listen" (`lib/speech`) to the chat: asks once whether the server can
 * voice messages, keeps one message playing at a time and stops it when the
 * chat changes, when a new answer starts or when the page is left.
 */

import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { baseUserHeaders } from "@/lib/api/aion";
import { apiBase } from "@/lib/config";
import { browserOutput } from "@/lib/speech/browser-output";
import { createSpeechApi, MessageSpeaker, type ListenState } from "@/lib/speech/speaker";

export type Listen = { state: ListenState; toggle: (messageId: string) => void };

/** `null` while the server has no voice to offer: the buttons are then not shown. */
export function useListen(userId: string, token: string | null | undefined, conversationId: string, streaming: boolean): Listen | null {
  const { api, speaker } = useMemo(() => {
    const api = createSpeechApi(apiBase(), baseUserHeaders(userId, token));
    return { api, speaker: new MessageSpeaker(api, browserOutput()) };
  }, [userId, token]);
  const [available, setAvailable] = useState(false);
  const state = useSyncExternalStore(speaker.subscribe, speaker.getState, speaker.getState);

  // Asked again on every chat: an admin may have switched the voice on or off meanwhile.
  useEffect(() => {
    let gone = false;
    void api.available().then((yes) => !gone && setAvailable(yes));
    return () => {
      gone = true;
    };
  }, [api, conversationId]);

  useEffect(() => () => speaker.stop(), [speaker, conversationId]);

  // The buttons are hidden while an answer is being written, so nothing may keep playing.
  useEffect(() => {
    if (streaming) speaker.stop();
  }, [speaker, streaming]);

  return available ? { state, toggle: (id) => speaker.toggle(id) } : null;
}

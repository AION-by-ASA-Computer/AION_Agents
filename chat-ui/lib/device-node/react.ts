"use client";

/**
 * Glue between the framework-free phone Node and React: one instance per tab,
 * fed with the browser's visibility, network and wake-lock events.
 */

import { useEffect, useSyncExternalStore } from "react";

import { browserDetector } from "./detection/controller.ts";
import { browserMedia } from "./browser-media.ts";
import { PhoneNode, type NodeState } from "./runtime.ts";
import { IdbNodeStore } from "./store.ts";

let instance: PhoneNode | null = null;

function platform(): string {
  const ua = navigator.userAgent;
  if (/android/i.test(ua)) return "android";
  return /iphone|ipad|ipod/i.test(ua) ? "ios" : "web";
}

async function readStatus() {
  const nav = navigator as Navigator & {
    getBattery?: () => Promise<{ level: number }>;
    connection?: { effectiveType?: string };
  };
  const battery = await nav.getBattery?.().catch(() => undefined);
  return {
    ...(battery ? { battery: battery.level } : {}),
    network: navigator.onLine ? (nav.connection?.effectiveType ?? "online") : "offline",
  };
}

/** Browser only. Survives client-side navigation from the pairing page to /device. */
export function getPhoneNode(): PhoneNode {
  if (instance) return instance;
  const node = new PhoneNode({
    store: new IdbNodeStore(),
    media: browserMedia,
    detectorFactory: browserDetector,
    fetchImpl: (url, init) => fetch(url, init),
    software: { name: "aion-phone", version: process.env.NEXT_PUBLIC_AION_VERSION || "0" },
    platform: platform(),
    readStatus,
  });
  instance = node;
  document.addEventListener("visibilitychange", () => void node.setVisible(document.visibilityState === "visible"));
  window.addEventListener("pagehide", () => void node.setVisible(false));
  window.addEventListener("pageshow", () => void node.setVisible(document.visibilityState === "visible"));
  window.addEventListener("online", () => node.online());
  void node.load();
  return node;
}

/** What is needed to run a Node; `false` means the page explains instead. */
export function deviceSupport(): "ok" | "insecure" | "unsupported" {
  if (!window.isSecureContext) return "insecure";
  return crypto.subtle && "indexedDB" in window && "WebSocket" in window ? "ok" : "unsupported";
}

const noop = () => () => {};

/** `null` during server rendering and in browsers that cannot run a Node. */
export function usePhoneNode(): { node: PhoneNode | null; state: NodeState | null; support: ReturnType<typeof deviceSupport> | null } {
  const support = useSyncExternalStore(noop, deviceSupport, () => null);
  const node = support === "ok" ? getPhoneNode() : null;
  const state = useSyncExternalStore(
    node ? node.subscribe : noop,
    () => node?.getState() ?? null,
    () => null,
  );
  return { node, state, support };
}

/**
 * Keeps the screen on while `active`. The browser releases the lock whenever the
 * page is hidden, so it is asked again on every return to the foreground.
 */
export function useWakeLock(active: boolean): void {
  useEffect(() => {
    if (!active || !("wakeLock" in navigator)) return;
    let lock: WakeLockSentinel | null = null;
    let cancelled = false;
    const acquire = async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const next = await navigator.wakeLock.request("screen");
        if (cancelled) void next.release();
        else lock = next;
      } catch {
        // Refused (low battery, power saver): the station still works while the screen is on.
      }
    };
    void acquire();
    document.addEventListener("visibilitychange", acquire);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", acquire);
      void lock?.release();
    };
  }, [active]);
}

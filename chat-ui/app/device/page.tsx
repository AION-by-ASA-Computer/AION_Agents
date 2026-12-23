/** Route of the phone-device page; the screen itself is a client component. */

import type { Metadata, Viewport } from "next";

import { DeviceScreen } from "@/components/device/DeviceScreen";

export const metadata: Metadata = { title: "Device" };
/** `cover` exposes the safe-area insets so the bottom bar clears the home indicator. */
export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default function Page() {
  return <DeviceScreen />;
}

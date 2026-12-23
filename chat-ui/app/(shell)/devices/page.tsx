/** Route `/devices`: the user's own paired devices (the phone side lives in `/device`). */

import { DevicesPanel } from "@/components/devices/DevicesPanel";

export default function DevicesPage() {
  return <DevicesPanel />;
}

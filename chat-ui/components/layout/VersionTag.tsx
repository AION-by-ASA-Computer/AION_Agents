/**
 * AION version in the bottom-right corner of the chat area (mounted by
 * MainShell), mirroring the version shown in the admin-ui sidebar footer.
 * Purely informational: muted, tiny, ignores the pointer so it never steals a
 * click from the composer or the content under it, and hidden on narrow
 * screens where the corner belongs to the composer.
 */
import { AGENT_VERSION } from "@/lib/version";

export function VersionTag() {
  if (!AGENT_VERSION) return null;
  return (
    <div
      aria-hidden
      className="pointer-events-none absolute bottom-1 right-3 z-10 hidden select-none text-[10px] tabular-nums tracking-wide text-muted-foreground/70 sm:block"
    >
      {AGENT_VERSION}
    </div>
  );
}

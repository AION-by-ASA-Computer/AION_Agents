/**
 * AION version baked in at build time (next.config.ts reads the repo's
 * version.json into NEXT_PUBLIC_AION_VERSION). Shown as "v1.2.3" in the
 * bottom-right corner of the chat area (components/layout/VersionTag.tsx),
 * with the same formatting as the admin-ui sidebar footer. Null when the build
 * carried no version, so the tag is hidden instead of showing a guess.
 */
const raw = (process.env.NEXT_PUBLIC_AION_VERSION || "").trim();

export const AGENT_VERSION: string | null = raw ? `v${raw.replace(/^v/, "")}` : null;

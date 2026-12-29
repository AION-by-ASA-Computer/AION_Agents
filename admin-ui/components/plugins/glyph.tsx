/**
 * Square logos of the Plugins page: the real one when AION found it (fetched by
 * the backend, never by the browser), else an icon of what the plugin contains
 * or a lettered tile. Decorative: the name always follows.
 */
import { AudioLines, Blocks, Brain, Database, Globe, LineChart, MapPin, Package, Server, Sparkles, TriangleAlert, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/cn";
import type { PluginItem } from "./api";

/** 40px on the installed shelf, 52px in the boxes to discover, 64px on a page. */
const SIZE = {
  md: "h-10 w-10 rounded-xl [&>svg]:h-5 [&>svg]:w-5",
  lg: "h-[52px] w-[52px] rounded-[14px] [&>svg]:h-6 [&>svg]:w-6",
  xl: "h-16 w-16 rounded-[18px] text-[24px] [&>svg]:h-8 [&>svg]:w-8",
} as const;
type Size = keyof typeof SIZE;

/** White tile, so transparent logos read in dark mode. `src` is a `data:` URL. */
function ImageTile({ src, size }: { src: string; size: Size }) {
  return (
    <span aria-hidden className={cn("flex shrink-0 items-center justify-center overflow-hidden bg-white ring-1 ring-inset ring-black/10", SIZE[size])}>
      {/* eslint-disable-next-line @next/next/no-img-element -- a small inline data URL: nothing to optimise */}
      <img src={src} alt="" className="h-full w-full object-contain" draggable={false} />
    </span>
  );
}

const TINTS = [
  "bg-sky-500/15 text-sky-800 dark:text-sky-200",
  "bg-violet-500/15 text-violet-800 dark:text-violet-200",
  "bg-emerald-500/15 text-emerald-800 dark:text-emerald-200",
  "bg-amber-500/15 text-amber-800 dark:text-amber-200",
  "bg-rose-500/15 text-rose-800 dark:text-rose-200",
  "bg-teal-500/15 text-teal-800 dark:text-teal-200",
];

/** Stable number from a name, so it keeps its colour between visits. */
export function hashOf(text: string): number {
  let hash = 0;
  for (const ch of text) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return hash;
}

/** Logo of a catalog entry or connector, else its first letter on a tint. */
export function EntryGlyph({ name, icon, size = "lg" }: { name: string; icon?: string; size?: Size }) {
  const brand = BRANDS[name];
  if (brand) return <BrandTile size={size}>{brand}</BrandTile>;
  if (icon) return <ImageTile src={icon} size={size} />;
  return (
    <span aria-hidden className={cn("flex shrink-0 items-center justify-center text-[15px] font-semibold ring-1 ring-inset ring-foreground/[0.06]", SIZE[size], TINTS[hashOf(name) % TINTS.length])}>
      {(name.match(/[a-z0-9]/i)?.[0] ?? "?").toUpperCase()}
    </span>
  );
}

function BrandTile({ size, children }: { size: Size; children: React.ReactNode }) {
  return <span aria-hidden className={cn("flex shrink-0 items-center justify-center bg-white ring-1 ring-inset ring-black/10", SIZE[size])}>{children}</span>;
}

const MICROSOFT = (
  <svg viewBox="0 0 21 21">
    <path fill="#f25022" d="M0 0h10v10H0z" />
    <path fill="#7fba00" d="M11 0h10v10H11z" />
    <path fill="#00a4ef" d="M0 11h10v10H0z" />
    <path fill="#ffb900" d="M11 11h10v10H11z" />
  </svg>
);

/** Logos of the connectors that ship with AION, by connector id. They only say what the connector reaches. */
const BRANDS: Record<string, React.ReactNode> = {
  gmail: (
    <svg viewBox="52 42 88 66">
      <path fill="#4285f4" d="M58 108h14V74L52 59v43c0 3.32 2.69 6 6 6" />
      <path fill="#34a853" d="M120 108h14c3.32 0 6-2.69 6-6V59l-20 15" />
      <path fill="#fbbc04" d="M120 48v26l20-15v-8c0-7.42-8.47-11.65-14.4-7.2" />
      <path fill="#ea4335" d="M72 74V48l24 18 24-18v26L96 92" />
      <path fill="#c5221f" d="M52 51v8l20 15V48l-5.6-4.2c-5.94-4.45-14.4-.22-14.4 7.2" />
    </svg>
  ),
  ms365: MICROSOFT,
  microsoft_sharepoint: MICROSOFT,
  microsoft_onedrive: MICROSOFT,
};

/** Icons of the plugins shipped with AION (`config_std/plugins`). */
const SHIPPED: Record<string, LucideIcon> = {
  aion: Blocks,
  mnemos: Brain,
  web_search: Globe,
  sql_query_memory: Database,
  prometheus: LineChart,
  grafana: LineChart,
  stt: AudioLines,
  geocoding: MapPin,
};

/** Logo of an installed plugin; a damaged one always shows the warning. */
export function PluginGlyph({ plugin: p, icon, size = "md" }: { plugin: PluginItem; icon?: string; size?: Size }) {
  if (!p.damaged && (icon || BRANDS[p.id])) return <EntryGlyph name={p.id} icon={icon} size={size} />;
  const [Icon, tint] = p.damaged
    ? [TriangleAlert, "bg-amber-500/15 text-amber-700 dark:text-amber-300"]
    : p.mcp_servers.length === 0 && p.native_tool_groups.length === 0
      ? [Sparkles, "bg-violet-500/15 text-violet-700 dark:text-violet-300"]
      : [SHIPPED[p.id] ?? (p.skills.length ? Package : Server), "bg-sky-500/15 text-sky-700 dark:text-sky-300"];
  return (
    <span aria-hidden className={cn("flex shrink-0 items-center justify-center ring-1 ring-inset ring-foreground/[0.06]", SIZE[size], tint)}>
      <Icon />
    </span>
  );
}

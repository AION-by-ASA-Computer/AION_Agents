/**
 * Icons of the access-rule views (group rule editor, user effective access).
 *
 * Resource icons reuse the ones of the admin navigation (`lib/admin-nav.ts`) so
 * a permission row looks like the page it unlocks; the state icons are the
 * shared visual vocabulary of Vietato / Nessuno / Concesso (control segments,
 * bulk actions, effective-access chips).
 */

import {
  Ban,
  BarChart3,
  Bot,
  Check,
  Clock,
  Key,
  KeyRound,
  LayoutDashboard,
  LogIn,
  MessageCircle,
  MessagesSquare,
  Minus,
  Radio,
  Send,
  Server,
  Settings,
  Settings2,
  Sparkles,
  UserRound,
  Cpu,
  Users,
  UsersRound,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type { ResourceType, RuleState } from "./shared";

/** One icon per rule state, used everywhere the state is shown. */
export const STATE_ICON: Record<RuleState, LucideIcon> = { deny: Ban, none: Minus, allow: Check };

/** Icon of each tab of the editor (`TABS` ids). */
export const TAB_ICON: Record<string, LucideIcon> = { profile: Bot, skill: Sparkles, mcp: Server, device: Cpu, authz: KeyRound };

/** Icon of the objects of each resource type in the list tabs. */
export const TYPE_ICON: Record<ResourceType, LucideIcon> = {
  profile: Bot,
  skill: Sparkles,
  mcp_server: Server,
  native_tool_group: Wrench,
  device: Cpu,
  admin_section: LayoutDashboard,
  chat_feature: MessagesSquare,
};

/** Icon of the two panels of the "Autorizzazioni" table (column titles, mobile cell labels). */
export const PANEL_ICON = { admin_section: LayoutDashboard, chat_feature: MessagesSquare } as const;

/** Icon of each section of the "Autorizzazioni" table (`AUTHZ_SECTIONS` ids). */
export const SECTION_ICON: Record<string, LucideIcon> = { agents: Bot, channels: Radio, users: Users, platform: Settings2, other: KeyRound };

/** Icon of each row of the "Autorizzazioni" table (`AUTHZ_SECTIONS` row ids). */
export const ROW_ICON: Record<string, LucideIcon> = {
  profiles: Bot,
  skills: Sparkles,
  mcp: Server,
  devices: Cpu,
  schedules: Clock,
  whatsapp: MessageCircle,
  telegram: Send,
  accounts: UserRound,
  groups: UsersRound,
  signin: LogIn,
  service_accounts: KeyRound,
  api_keys: Key,
  settings: Settings,
  observability: BarChart3,
};

/**
 * Route `/plugins`: skills and MCP servers as whole plugins, with the marketplace.
 * Replaces the pages Skill (`/skills`) and MCP Hub (`/hub`), which redirect here.
 */
import { PluginsPage } from "@/components/plugins/PluginsPage";

export default function Page() {
  return <PluginsPage />;
}

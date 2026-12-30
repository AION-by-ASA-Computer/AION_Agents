"use client";

/**
 * Former admin page "MCP Hub": skills and MCP servers are now plugins, managed in the page
 * Plugin (`/plugins`). Kept as a redirect so bookmarks and old links keep working.
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function RedirectPage() {
  const router = useRouter();
  useEffect(() => {
    // `router.replace` applies the basePath (`/admin` in production).
    router.replace("/plugins");
  }, [router]);
  return null;
}

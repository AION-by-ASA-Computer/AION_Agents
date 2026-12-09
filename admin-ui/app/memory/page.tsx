"use client";

/**
 * Former admin page "Memoria": it only managed projects, so it became the
 * page Progetti (`/projects`, permission `projects`, PLAN_projects.md phase 0).
 * Kept as a redirect so bookmarks and old links keep working.
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function MemoryRedirectPage() {
  const router = useRouter();
  useEffect(() => {
    // `router.replace` applies the basePath (`/admin` in production).
    router.replace("/projects");
  }, [router]);
  return null;
}

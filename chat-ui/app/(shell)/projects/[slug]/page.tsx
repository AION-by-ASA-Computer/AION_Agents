import { ProjectWorkspace } from "@/components/projects/ProjectWorkspace";

/** Route `/projects/<slug>`: inside one project workspace (PLAN_projects.md). */
export default async function ProjectPage({
  params,
  searchParams,
}: {
  params: Promise<{ slug: string }>;
  searchParams: Promise<{ open?: string | string[] }>;
}) {
  const { slug } = await params;
  // Set by the posters of the project list: `?open=settings`, `?open=chat`.
  const { open } = await searchParams;
  return <ProjectWorkspace key={slug} slug={slug} open={open === "settings" || open === "chat" ? open : undefined} />;
}

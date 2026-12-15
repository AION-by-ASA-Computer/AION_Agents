import { ProjectWorkspace } from "@/components/projects/ProjectWorkspace";

/** Route `/projects/<slug>`: inside one project workspace (PLAN_projects.md). */
export default async function ProjectPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  return <ProjectWorkspace slug={slug} />;
}

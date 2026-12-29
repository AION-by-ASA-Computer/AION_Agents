/**
 * Paginated document loading helpers shared by the agent files panel and the
 * project files section. Refreshing a list must keep the pages already loaded
 * with "Carica altri" instead of resetting to the first page.
 */

export type PageResult<T> = { items: T[]; total: number };

export type FetchPagesOptions = {
  pageSize: number;
  maxPageSize?: number;
  /** Number of items the caller already shows (0 = fresh first page). */
  minItems?: number;
};

export async function fetchDocumentPages<T extends { id?: string }>(
  fetchPage: (offset: number, limit: number) => Promise<PageResult<T>>,
  options: FetchPagesOptions,
): Promise<{ items: T[]; total: number }> {
  const maxPageSize = Math.max(1, options.maxPageSize ?? 500);
  const pageSize = Math.min(maxPageSize, Math.max(1, options.pageSize));
  const target = Math.max(pageSize, options.minItems ?? pageSize);
  const items: T[] = [];
  const seen = new Set<string>();
  let offset = 0;
  let total = 0;
  while (offset < target) {
    const limit = Math.min(maxPageSize, target - offset);
    const page = await fetchPage(offset, limit);
    total = page.total;
    if (page.items.length === 0) break;
    for (const item of page.items) {
      if (item.id) {
        if (seen.has(item.id)) continue;
        seen.add(item.id);
      }
      items.push(item);
    }
    offset += page.items.length;
    if (offset >= total) break;
  }
  return { items, total };
}

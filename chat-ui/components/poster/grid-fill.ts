/**
 * Columns the dashed "new" tile takes to fill the last row of a poster grid.
 * Used by the agents, projects and automations grids, whose first poster is two columns wide.
 */
import type { CSSProperties } from 'react'

/**
 * @param count posters before the tile, the first being double width
 * @returns `--s3` / `--s2` (columns in the 3 and 2 column layouts, see poster.css) and `--i`, its turn in the entrance
 */
export function tileSpan(count: number): CSSProperties {
  // The double poster counts as two cells.
  const cells = count + 1
  return { '--s3': 3 - (cells % 3), '--s2': 2 - (cells % 2), '--i': count } as CSSProperties
}

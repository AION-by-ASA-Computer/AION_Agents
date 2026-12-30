/**
 * Decide whether the chat composer should be in its expanded multi-line
 * layout. Once expanded, it stays expanded until the input is cleared: the
 * multi-line layout widens the textarea (buttons move below it), so checking
 * "it fits now" there would flip back to single-line, overflow there, and
 * loop forever (React "Maximum update depth exceeded").
 */
export function nextComposerMultiline({
  value,
  wasMultiline,
  scrollHeight,
  scrollWidth,
  clientWidth,
}: {
  value: string;
  wasMultiline: boolean;
  scrollHeight: number;
  scrollWidth: number;
  clientWidth: number;
}): boolean {
  const trimmed = value.trim();
  if (!trimmed) return false;
  if (value.includes("\n")) return true;
  if (wasMultiline) return true;
  return scrollHeight > 34 || scrollWidth > clientWidth + 4 || value.length > 40;
}

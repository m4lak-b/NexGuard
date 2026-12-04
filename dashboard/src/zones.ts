/** Zone colours: each restricted zone keeps its colour in Settings and in the live camera view
 *  (by its place in the list), so two zones on the same picture are easy to tell apart. Blue is
 *  left for people. */
export const ZONE_COLORS = ["#D92D20", "#F79009", "#7A5AF8", "#DD2590", "#0E9384", "#CA8504", "#6172F3", "#E04F16"];
export const zoneColor = (index: number) => ZONE_COLORS[((index % ZONE_COLORS.length) + ZONE_COLORS.length) % ZONE_COLORS.length];
/** "#D92D20" + 0.15 → "rgba(217,45,32,0.15)" */
export function withAlpha(hex: string, alpha: number) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
}

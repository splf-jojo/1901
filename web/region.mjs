export function regionOverlap(points, box) {
  let clipped = points;
  const [x1, y1, x2, y2] = box;
  if (x2 <= x1 || y2 <= y1) return 0;
  for (const [axis, bound, direction] of [[0, x1, 1], [0, x2, -1], [1, y1, 1], [1, y2, -1]]) {
    if (clipped.length < 3) return 0;
    const next = [];
    let previous = clipped.at(-1);
    for (const point of clipped) {
      const inside = (point[axis] - bound) * direction >= 0;
      const previousInside = (previous[axis] - bound) * direction >= 0;
      if (inside !== previousInside) {
        const proportion = (bound - previous[axis]) / (point[axis] - previous[axis]);
        next.push(previous.map((value, index) => value + proportion * (point[index] - value)));
      }
      if (inside) next.push(point);
      previous = point;
    }
    clipped = next;
  }
  const twiceArea = clipped.reduce((area, [x, y], index) => {
    const [nextX, nextY] = clipped[(index + 1) % clipped.length];
    return area + x * nextY - y * nextX;
  }, 0);
  return Math.min(1, Math.abs(twiceArea) / (2 * (x2 - x1) * (y2 - y1)));
}

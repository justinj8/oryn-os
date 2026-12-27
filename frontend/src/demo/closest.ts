/** "Did you mean …?": the closest of a list of phrases, measured the way Python's difflib does it. */

/** The longest run of characters both have within these bounds: the earliest one, when several are as long. */
function longest(a: string, b: string, [aFrom, aTo, bFrom, bTo]: number[]): [number, number, number] {
  let best: [number, number, number] = [aFrom, bFrom, 0];
  let before = new Map<number, number>();
  for (let i = aFrom; i < aTo; i++) {
    const row = new Map<number, number>();
    for (let j = bFrom; j < bTo; j++) {
      if (a[i] !== b[j]) continue;
      const size = (before.get(j - 1) ?? 0) + 1;
      row.set(j, size);
      if (size > best[2]) best = [i - size + 1, j - size + 1, size];
    }
    before = row;
  }
  return best;
}

function matching(a: string, b: string, [aFrom, aTo, bFrom, bTo] = [0, a.length, 0, b.length]): number {
  const [i, j, size] = longest(a, b, [aFrom, aTo, bFrom, bTo]);
  return size && size + matching(a, b, [aFrom, i, bFrom, j]) + matching(a, b, [i + size, aTo, j + size, bTo]);
}

export function closest(word: string, among: readonly string[], least: number): string | undefined {
  const scored = among.map((x) => ({ x, score: (2 * matching(x, word)) / (x.length + word.length || 1) })).filter((s) => s.score >= least);
  return scored.sort((p, q) => q.score - p.score || (p.x < q.x ? 1 : -1))[0]?.x;
}

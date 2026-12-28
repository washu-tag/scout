/** Runs ``fn`` on each item in turn, at most ``n`` at once, and takes no more once ``signal``
    aborts. ``onEach`` follows each item done. */
export async function pool<T>(
  items: readonly T[],
  n: number,
  fn: (item: T, k: number) => Promise<void>,
  { onEach, signal }: { onEach?: () => void; signal?: AbortSignal } = {},
) {
  let next = 0;
  await Promise.all(
    Array.from({ length: Math.min(n, items.length) }, async () => {
      while (next < items.length && !signal?.aborted) {
        const k = next++;
        await fn(items[k], k);
        onEach?.();
      }
    }),
  );
}

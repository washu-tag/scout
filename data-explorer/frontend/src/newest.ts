import { useCallback, useState } from 'react';
import type { SessionPage, SessionQuery } from './types';

/** A read of a project's sessions, with the query that asked for it. */
export type Read = SessionPage & { query: SessionQuery };

export type Offer = (read: Read) => void;

/** Whether a query reads every session of a project. */
export const unfiltered = (q: SessionQuery) => !q.q && !q.modality?.length && !q.from && !q.to;

const at = (read: Read) => read.asOf ?? 0;

/**
 * The read of all the project's sessions that a part of the page shows: the page's `held`
 * read, unless `own` is a read of all of them built later. A filtered `own` doesn't count.
 */
export function shown(held: Read | null, own?: Read | null): Read | null {
  const all = own && unfiltered(own.query) ? own : null;
  if (!held || !all) return held || all;
  return at(all) > at(held) ? all : held;
}

/**
 * A project page's read of all its sessions, which its header, overview and Sessions tab count
 * from, so they agree while the project fills. `offer` takes each read the page makes and keeps
 * a read of all the sessions unless the one held was built later, so of two built at the same
 * time the later to arrive is kept.
 */
export function useNewest(): [Read | null, Offer] {
  const [held, setHeld] = useState<Read | null>(null);
  const offer = useCallback<Offer>((read) => {
    if (unfiltered(read.query)) setHeld((cur) => (cur && at(cur) > at(read) ? cur : read));
  }, []);
  return [held, offer];
}

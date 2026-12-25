import { useCallback, useEffect, useRef, useState } from "react";

import { onTimer } from "../api/client";

export interface Loadable<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => Promise<void>;
  setData: (value: T | null) => void;
}

/** Load a value when `deps` change; ignores results from superseded requests. */
export function useLoad<T>(loader: (() => Promise<T>) | null, deps: unknown[]): Loadable<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const token = useRef(0);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  const reload = useCallback(async () => {
    const fn = loaderRef.current;
    token.current += 1;
    const mine = token.current;
    if (!fn) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const value = await fn();
      if (token.current === mine) {
        setData(value);
        setError(null);
      }
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, error, loading, reload, setData };
}

/** Whether `active` has been true for `ms`: then what is awaited is explained, not only shown. */
export function useWaiting(active: boolean, ms = 1500): boolean {
  const [long, setLong] = useState(false);
  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => setLong(true), ms);
    return () => {
      window.clearTimeout(timer);
      setLong(false);
    };
  }, [active, ms]);
  return active && long;
}

/** Call `fn` every `ms` while `active` is true. What it asks the server is marked as asked by
 * a timer, so that a page nobody uses does not keep its session in use. */
export function useInterval(fn: () => void, ms: number, active: boolean): void {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => onTimer(() => ref.current()), ms);
    return () => window.clearInterval(timer);
  }, [ms, active]);
}

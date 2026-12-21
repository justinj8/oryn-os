import { useSyncExternalStore } from "react";

/*
 * A per-device preference kept in localStorage and shared by every component that reads it, like the
 * theme. Other open windows of the site follow along through the storage event. The fallback is not
 * stored, so clearing a choice returns to the default.
 */
export function createPref<T extends string>(key: string, values: readonly T[], fallback: T, apply?: (v: T) => void) {
  const read = (): T => {
    try {
      const v = localStorage.getItem(key);
      return values.includes(v as T) ? (v as T) : fallback;
    } catch {
      return fallback;
    }
  };
  let current: T = typeof window === "undefined" ? fallback : read();
  if (typeof window !== "undefined") apply?.(current);
  const listeners = new Set<() => void>();
  const set = (v: T) => {
    current = v;
    apply?.(v);
    listeners.forEach((l) => l());
  };
  const subscribe = (onChange: () => void) => {
    listeners.add(onChange);
    const onStorage = (e: StorageEvent) => e.key === key && set(read());
    window.addEventListener("storage", onStorage);
    return () => {
      listeners.delete(onChange);
      window.removeEventListener("storage", onStorage);
    };
  };
  const write = (v: T) => {
    try {
      if (v === fallback) localStorage.removeItem(key);
      else localStorage.setItem(key, v);
    } catch {
      /* private mode: the choice lasts for this page only */
    }
    set(v);
  };
  return function usePref(): [T, (v: T) => void] {
    return [useSyncExternalStore(subscribe, () => current, () => fallback), write];
  };
}

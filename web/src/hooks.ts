import { useEffect, useRef, useState, type RefObject } from "react";

/** Current time in ms, refreshed every `intervalMs`. */
export function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}

export function readStorage<V>(key: string, fallback: V): V {
  try {
    const raw = localStorage.getItem(key);
    return raw == null ? fallback : (JSON.parse(raw) as V);
  } catch {
    return fallback;
  }
}

export function writeStorage(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage can be blocked (private mode); the value just is not remembered.
  }
}

/**
 * True when `value` differs from what it was when it first became non-null.
 * Used by editors to know whether closing would lose typed changes.
 */
export function useDirtySnapshot(value: unknown): boolean {
  const snapshot = useRef<string | null>(null);
  if (value === null || value === undefined) {
    snapshot.current = null;
    return false;
  }
  const json = JSON.stringify(value);
  if (snapshot.current === null) snapshot.current = json;
  return json !== snapshot.current;
}

// Escape handling: only the top-most layer (sheet, popover) reacts.
const escapeStack: Array<{ current: () => void }> = [];

function onGlobalKeyDown(e: KeyboardEvent) {
  if (e.key !== "Escape" || escapeStack.length === 0) return;
  e.preventDefault();
  escapeStack[escapeStack.length - 1].current();
}

/** Call `handler` on Escape while `active`, if this is the newest active layer. */
export function useEscape(active: boolean, handler: () => void): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => {
    if (!active) return;
    const entry = { current: () => ref.current() };
    if (escapeStack.length === 0) window.addEventListener("keydown", onGlobalKeyDown);
    escapeStack.push(entry);
    return () => {
      const i = escapeStack.indexOf(entry);
      if (i >= 0) escapeStack.splice(i, 1);
      if (escapeStack.length === 0) window.removeEventListener("keydown", onGlobalKeyDown);
    };
  }, [active]);
}

let scrollLocks = 0;

/** Stop the page behind a sheet from scrolling while the sheet is open. */
export function useBodyScrollLock(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    scrollLocks += 1;
    document.body.style.overflow = "hidden";
    return () => {
      scrollLocks -= 1;
      if (scrollLocks === 0) document.body.style.overflow = "";
    };
  }, [active]);
}

/** Close a popover when the person clicks or taps outside `ref`, or presses Escape. */
export function useDismiss(
  open: boolean,
  ref: RefObject<HTMLElement>,
  onClose: () => void
): void {
  const cb = useRef(onClose);
  cb.current = onClose;
  useEscape(open, () => cb.current());
  useEffect(() => {
    if (!open) return;
    const handler = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) cb.current();
    };
    document.addEventListener("pointerdown", handler);
    return () => document.removeEventListener("pointerdown", handler);
  }, [open, ref]);
}

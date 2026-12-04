import { useEffect } from "react";

/**
 * Subscribe to an event on a Sakuga element (React does not wire custom events for us).
 *
 * Takes the element itself, not a ref object. Pass an element held in state (via a
 * callback ref) so the listener is attached as soon as the element actually mounts,
 * including when it renders later than the component (after a loading state) or is
 * remounted by a changing `key`. A ref object would never trigger this effect again.
 */
export function useSakugaEvent<E extends HTMLElement, D = unknown>(
  element: E | null,
  type: string,
  handler: (event: CustomEvent<D>) => void,
): void {
  useEffect(() => {
    if (!element) return;
    const listener = (event: Event) => handler(event as CustomEvent<D>);
    element.addEventListener(type, listener);
    return () => element.removeEventListener(type, listener);
  }, [element, type, handler]);
}

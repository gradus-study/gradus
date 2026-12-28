// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The browser's media queries for a phone or a wide screen, so pages read
 * their device class through the real `useDevice`. `isMobile()` is asked on
 * every query; flipping it and rendering again shows the other layout, and
 * `viewportChanged()` tells listening pages at once, as a resize does.
 */
const listeners = new Set<() => void>();

function widthMatches(query: string, width: number): boolean {
  const max = /max-width:\s*(\d+)px/.exec(query);
  const min = /min-width:\s*(\d+)px/.exec(query);
  if (max && width > Number(max[1])) return false;
  if (min && width < Number(min[1])) return false;
  return Boolean(max || min);
}

export function installViewport(isMobile: () => boolean) {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      media: query,
      get matches() {
        return widthMatches(query, isMobile() ? 375 : 1280);
      },
      onchange: null,
      addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
      addListener: (listener: () => void) => listeners.add(listener),
      removeListener: (listener: () => void) => listeners.delete(listener),
      dispatchEvent: () => true,
    }),
  });
}

export function viewportChanged() {
  for (const listener of Array.from(listeners)) listener();
}

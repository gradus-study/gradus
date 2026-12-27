// MIT-licensed project file (not derived from DeepTutor sources).
// The source detail URL state used by question source tests.

// The page keeps the open source in `?source=`; this stand-in router keeps the query in memory.
export const nav = (() => {
  let query = "";
  const listeners = new Set<() => void>();
  return {
    router: {
      replace: () => {},
      push: (href: string) => nav.go(href),
    },
    get: () => query,
    go: (href: string) => {
      query = href.includes("?") ? href.slice(href.indexOf("?") + 1) : "";
      listeners.forEach((listener) => listener());
    },
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
})();

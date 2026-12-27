"use client";
// Modified by the Gradus project, 2026.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import type { Capability } from "@/lib/capability-routes";
import { spread } from "@/core/http/try-again";
import { apiFetch, apiUrl } from "@/core/http/client";
import { listLLMOptions } from "@/lib/llm-options";

const RETRY_DELAYS_MS = [500, 1000] as const;
/** The server is there but could not decide yet, so it is worth a longer wait. */
const BUSY_RETRY_DELAYS_MS = [1_000, 2_000, 4_000, 8_000, 8_000, 8_000] as const;

type ProbeError = Error & { status?: number };

function probeError(reason: unknown): ProbeError {
  if (reason instanceof Error) return reason as ProbeError;
  return new Error(String(reason));
}

type CapabilityAccessValue = {
  /** Blocks gated content during the first probe and its automatic retries. */
  loading: boolean;
  /** While loading: the server could not say yet, and is asked again in a moment. */
  retrying: boolean;
  /** Initial probe failure after retries; background failures retain prior access. */
  error: Error | null;
  /** A settings catalog grants administrators access without a per-user model. */
  isAdmin: boolean;
  /** Whether the last accepted probe found an available chat model. */
  hasLlm: boolean;
  /** Unknown access stays permissive; consumers must check loading and error first. */
  has: (capability: Capability) => boolean;
  /** Manual retry starts a fresh bounded probe sequence. */
  refresh: () => Promise<boolean>;
};

const DEFAULT_VALUE: CapabilityAccessValue = {
  loading: false,
  retrying: false,
  error: null,
  isAdmin: true,
  hasLlm: true,
  has: () => true,
  refresh: async () => true,
};

const CapabilityAccessContext =
  createContext<CapabilityAccessValue>(DEFAULT_VALUE);

export function useCapabilityAccess(): CapabilityAccessValue {
  return useContext(CapabilityAccessContext);
}

export function CapabilityAccessProvider({
  children,
}: {
  children: ReactNode;
}) {
  const [isAdmin, setIsAdmin] = useState(true);
  const [hasLlm, setHasLlm] = useState(true);
  const [hasResult, setHasResult] = useState(false);
  const [loading, setLoading] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const requestIdRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(false);
  const hasResultRef = useRef(false);

  const probeOnce = useCallback(async (): Promise<{
    isAdmin: boolean;
    hasLlm: boolean;
  }> => {
    const res = await apiFetch(apiUrl("/api/settings"));
    if (!res.ok) {
      throw Object.assign(new Error(`Settings request failed: ${res.status}`), {
        status: res.status,
      });
    }
    const payload = (await res.json()) as { catalog?: unknown };
    if (payload.catalog) {
      return { isAdmin: true, hasLlm: true };
    }
    const { options } = await listLLMOptions({ waitForAnswer: false });
    return { isAdmin: false, hasLlm: options.length > 0 };
  }, []);

  const runProbe = useCallback(
    async (showInitialLoading: boolean): Promise<boolean> => {
      const requestId = ++requestIdRef.current;
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = null;
      if (showInitialLoading && !hasResultRef.current) {
        setLoading(true);
        setRetrying(false);
        setError(null);
      }

      for (let attempt = 0; ; attempt += 1) {
        try {
          const result = await probeOnce();
          if (!mountedRef.current || requestId !== requestIdRef.current)
            return false;
          setIsAdmin(result.isAdmin);
          setHasLlm(result.hasLlm);
          hasResultRef.current = true;
          setHasResult(true);
          setError(null);
          setLoading(false);
          return true;
        } catch (reason) {
          if (!mountedRef.current || requestId !== requestIdRef.current)
            return false;
          const failure = probeError(reason);
          if (failure.status === 401 || failure.status === 403) {
            if (!hasResultRef.current) setLoading(false);
            return false;
          }
          const isBusy = failure.status === 503;
          const delays = isBusy ? BUSY_RETRY_DELAYS_MS : RETRY_DELAYS_MS;
          if (attempt >= delays.length) {
            if (!hasResultRef.current) {
              setError(failure);
              setLoading(false);
            }
            return false;
          }
          setRetrying(isBusy);
          await new Promise<void>((resolve) => {
            timerRef.current = setTimeout(() => {
              timerRef.current = null;
              resolve();
            }, spread(delays[attempt]));
          });
          if (!mountedRef.current || requestId !== requestIdRef.current)
            return false;
        }
      }
    },
    [probeOnce],
  );

  const refresh = useCallback(
    () => runProbe(!hasResult),
    [hasResult, runProbe],
  );

  useEffect(() => {
    mountedRef.current = true;
    queueMicrotask(() => {
      if (mountedRef.current) void runProbe(true);
    });
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = null;
    };
  }, [runProbe]);

  useEffect(() => {
    const refreshSilently = () => void runProbe(false);
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshSilently();
    };
    window.addEventListener("focus", refreshSilently);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener("focus", refreshSilently);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [runProbe]);

  const has = useCallback(
    (_capability: Capability): boolean => isAdmin || !hasResult || hasLlm,
    [isAdmin, hasResult, hasLlm],
  );

  return (
    <CapabilityAccessContext.Provider
      value={{ loading, retrying, error, isAdmin, hasLlm, has, refresh }}
    >
      {children}
    </CapabilityAccessContext.Provider>
  );
}

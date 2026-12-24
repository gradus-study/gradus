"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useMemo } from "react";
import type {
  ProviderServiceOverrides,
  ServiceName,
} from "@/lib/model-catalog-types";
import { PROVIDER_SERVICES } from "@/lib/provider-registry";

export type ProviderAdvancedOptions = {
  overrides: ProviderServiceOverrides;
  /** What the built-in adapter table says before any manual override. */
  autoServices: readonly ServiceName[];
  bindingFor?: (service: ServiceName) => string | undefined;
  onOverridesChange: (next: ProviderServiceOverrides) => void;
  onOverridesUpdate?: (
    updater: (current: ProviderServiceOverrides) => ProviderServiceOverrides,
  ) => void;
};

/**
 * Any stored service entry means the user has taken over from the adapter
 * table. An empty object is the automatic state, not a row of "off" switches.
 */
export function providerAdvancedIsManual(
  overrides: ProviderServiceOverrides,
): boolean {
  return Object.keys(overrides).length > 0;
}

/**
 * The selected tags: a manual entry wins, everything else still follows the
 * built-in adapter table. Keeping the two sources separate is what makes
 * "restore auto" exact instead of another manual snapshot.
 */
export function providerAdvancedSelection(
  overrides: ProviderServiceOverrides,
  autoServices: readonly ServiceName[],
): ServiceName[] {
  return PROVIDER_SERVICES.filter((service) =>
    overrides[service]
      ? overrides[service].enabled
      : autoServices.includes(service),
  );
}

export function toggleProviderServiceOverride(
  overrides: ProviderServiceOverrides,
  autoServices: readonly ServiceName[],
  service: ServiceName,
  bindingFor?: (service: ServiceName) => string | undefined,
): ProviderServiceOverrides {
  const nextSelected = new Set(
    providerAdvancedSelection(overrides, autoServices),
  );
  if (nextSelected.has(service)) nextSelected.delete(service);
  else nextSelected.add(service);

  const next: ProviderServiceOverrides = { ...overrides };
  for (const item of PROVIDER_SERVICES) {
    const binding = overrides[item]?.binding ?? bindingFor?.(item);
    next[item] = {
      ...overrides[item],
      enabled: nextSelected.has(item),
      ...(binding ? { binding } : {}),
    };
  }
  return next;
}

/**
 * One row or dialog's view of service overrides.
 *
 * Toggling a tag materialises all seven services, because a manual decision is
 * then the complete answer rather than a patch over a table the user cannot
 * see. Restoring auto drops the patch entirely and lets that table answer
 * again.
 */
export function useProviderAdvanced({
  overrides,
  autoServices,
  bindingFor,
  onOverridesChange,
  onOverridesUpdate,
}: ProviderAdvancedOptions) {
  const manual = providerAdvancedIsManual(overrides);
  const selected = useMemo(
    () => providerAdvancedSelection(overrides, autoServices),
    [autoServices, overrides],
  );

  const toggleService = useCallback(
    (service: ServiceName) => {
      if (onOverridesUpdate) {
        onOverridesUpdate((latest) =>
          toggleProviderServiceOverride(
            latest,
            autoServices,
            service,
            bindingFor,
          ),
        );
        return;
      }
      onOverridesChange(
        toggleProviderServiceOverride(
          overrides,
          autoServices,
          service,
          bindingFor,
        ),
      );
    },
    [autoServices, bindingFor, onOverridesChange, onOverridesUpdate, overrides],
  );

  const resetAuto = useCallback(
    () =>
      onOverridesUpdate ? onOverridesUpdate(() => ({})) : onOverridesChange({}),
    [onOverridesChange, onOverridesUpdate],
  );

  return { manual, selected, toggleService, resetAuto };
}

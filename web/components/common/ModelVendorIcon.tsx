// MIT-licensed project file (not derived from DeepTutor sources).

import { Cpu } from "lucide-react";
import ProviderIcon from "@/components/common/ProviderIcon";
import { detectModelVendor } from "@/lib/model-vendor";

/**
 * The mark for a model's own vendor.
 *
 * Deferred to `ProviderIcon` so bundled files keep their mono/dark treatment.
 * An id that names no vendor gets a neutral model glyph rather than the
 * gateway's provider mark: the gateway is not the vendor.
 */
export default function ModelVendorIcon({
  modelId,
  size = 16,
  className,
}: {
  modelId?: string | null;
  size?: number;
  className?: string;
}) {
  const vendor = detectModelVendor(modelId);
  if (vendor) {
    return <ProviderIcon provider={vendor} size={size} className={className ?? ""} />;
  }
  return (
    <Cpu
      size={size}
      strokeWidth={1.7}
      aria-hidden
      className={`shrink-0 ${className ?? ""}`.trim()}
    />
  );
}

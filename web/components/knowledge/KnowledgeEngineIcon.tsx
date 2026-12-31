// Modified by the Gradus project, 2026.
import { Database } from "lucide-react";

export function knowledgeSourceIconId(input: {
  provider?: string | null;
  type?: string | null;
}): string | null {
  return typeof input.provider === "string" ? input.provider.trim() || null : null;
}

export default function KnowledgeEngineIcon({
  size = 20,
  className = "",
}: {
  engine?: string | null;
  size?: number;
  className?: string;
}) {
  return (
    <Database
      size={size}
      strokeWidth={1.7}
      className={`shrink-0 ${className}`.trim()}
    />
  );
}

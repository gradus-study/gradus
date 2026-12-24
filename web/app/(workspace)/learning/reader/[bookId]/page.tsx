// MIT-licensed project file (not derived from DeepTutor sources).
import { Suspense } from "react";

import { TmReader } from "@/features/ui-layout/tm/reader/TmReader";

export default function ReaderRoute() {
  return (
    <Suspense fallback={<div aria-busy="true" className="h-full bg-[var(--background)]" />}>
      <TmReader />
    </Suspense>
  );
}

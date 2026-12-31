// Modified by the Gradus project, 2026.
import UtilitySidebar from "@/components/sidebar/UtilitySidebar";
import AppShell from "@/components/layout/AppShell";
import { LayoutPageBar } from "@/features/ui-layout/slots";
import { CapabilityAccessProvider } from "@/components/access/CapabilityAccessContext";
import CapabilityGate from "@/components/access/CapabilityGate";
import { Suspense } from "react";

export default function UtilityLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <CapabilityAccessProvider>
      <Suspense>
        <AppShell sidebar={<UtilitySidebar />} pageBar={<LayoutPageBar />}>
          <CapabilityGate>{children}</CapabilityGate>
        </AppShell>
      </Suspense>
    </CapabilityAccessProvider>
  );
}

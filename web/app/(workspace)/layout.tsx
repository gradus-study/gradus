// Modified by the Gradus project, 2026.
import { PageCustomizationProvider } from "@/context/PageCustomizationContext";
import WorkspaceSidebar from "@/components/sidebar/WorkspaceSidebar";
import AppShell from "@/components/layout/AppShell";
import { LayoutPageBar } from "@/features/ui-layout/slots";
import { CapabilityAccessProvider } from "@/components/access/CapabilityAccessContext";
import CapabilityGate from "@/components/access/CapabilityGate";
import { ChatRuntimeProvider } from "@/features/chat";
import { Suspense } from "react";
import { WorkspaceRuntimeBoundary } from "@/components/workspaces/WorkspaceRuntimeBoundary";

export default function WorkspaceLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <CapabilityAccessProvider>
      <PageCustomizationProvider>
        <Suspense>
          <WorkspaceRuntimeBoundary>
            <ChatRuntimeProvider>
              <AppShell sidebar={<WorkspaceSidebar />} pageBar={<LayoutPageBar />}>
                <CapabilityGate>{children}</CapabilityGate>
              </AppShell>
            </ChatRuntimeProvider>
          </WorkspaceRuntimeBoundary>
        </Suspense>
    </PageCustomizationProvider>
    </CapabilityAccessProvider>
  );
}

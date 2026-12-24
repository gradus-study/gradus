// Modified by the Gradus project, 2026.
import { PageCustomizationProvider } from "@/context/PageCustomizationContext";
import CalendarRuntime from "@/features/calendar/components/CalendarRuntime";
import TaskBoardRuntime from "@/components/tasks/TaskBoardRuntime";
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
            <CalendarRuntime>
              {/* Inside the boundary: each workspace has its own board. */}
              <TaskBoardRuntime>
                <ChatRuntimeProvider>
                  <AppShell sidebar={<WorkspaceSidebar />} pageBar={<LayoutPageBar />}>
                    <CapabilityGate>{children}</CapabilityGate>
                  </AppShell>
                </ChatRuntimeProvider>
              </TaskBoardRuntime>
            </CalendarRuntime>
          </WorkspaceRuntimeBoundary>
        </Suspense>
    </PageCustomizationProvider>
    </CapabilityAccessProvider>
  );
}

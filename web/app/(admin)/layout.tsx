// Modified by the Gradus project, 2026.
import AdminPanelMain from "@/components/admin/AdminPanelMain";
import {
  ModelCatalogProvider,
  SettingsProvider,
  UiSettingsProvider,
} from "@/features/settings/store";
import { SettingsAccessProvider } from "@/features/settings/navigation/SettingsAccessProvider";

export default function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <SettingsProvider>
      <SettingsAccessProvider>
        <UiSettingsProvider>
          <ModelCatalogProvider>
            <AdminPanelMain>{children}</AdminPanelMain>
          </ModelCatalogProvider>
        </UiSettingsProvider>
      </SettingsAccessProvider>
    </SettingsProvider>
  );
}

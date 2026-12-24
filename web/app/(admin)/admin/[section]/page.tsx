// MIT-licensed project file (not derived from DeepTutor sources).
import AdminPanelContent from "@/components/admin/AdminPanelContent";

export default async function AdminSectionPage({
  params,
}: {
  params: Promise<{ section: string }>;
}) {
  const { section } = await params;
  return <AdminPanelContent section={section} />;
}

// MIT-licensed project file (not derived from DeepTutor sources).
import UserDetailPage from "@/features/multi-user/components/UserDetailPage";

export default async function AdminUserDetailRoute({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <UserDetailPage userId={id} />;
}

// MIT-licensed project file (not derived from DeepTutor sources).

import ChatWorkspace from "@/features/chat/components/ChatWorkspace";

export default function ChatLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <>
      <ChatWorkspace />
      {children}
    </>
  );
}

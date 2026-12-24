"use client";
// Modified by the Gradus project, 2026.
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import { VoicePlaybackPrefs } from "./VoicePlaybackPrefs";
export default function VoiceSettingsPage() {
  return (
    <div>
      <VoicePlaybackPrefs />
      <AdminModelsWorkspace initialTab="voice" />
    </div>
  );
}

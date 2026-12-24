"use client";
// Modified by the Gradus project, 2026.
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import { VoicePlaybackPrefs } from "./VoicePlaybackPrefs";
export default function TtsSettingsPage() {
  return (
    <div>
      <VoicePlaybackPrefs />
      <AdminModelsWorkspace initialTab="voice" initialService="tts" />
    </div>
  );
}

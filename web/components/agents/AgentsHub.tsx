"use client";

import MyAgentsSection from "@/components/space/MyAgentsSection";

/**
 * "My Agents" hub — the top-level page: the imported-history agents (replay
 * and continue past transcripts).
 */
export default function AgentsHub() {
  return (
    <div className="space-y-12">
      <MyAgentsSection />
    </div>
  );
}

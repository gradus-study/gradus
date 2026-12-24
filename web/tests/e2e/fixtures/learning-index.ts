// Modified by the Gradus project, 2026.
import type { LearningSources } from "../../../lib/learning-dashboard";

export const emptyLearningIndex: { sources: LearningSources; failed: string[] } = {
  sources: { mastery: [], practice: [] },
  failed: [],
};

"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/attachment-limits.ts.

import { useEffect, useState } from "react";

import {
  type AttachmentLimits,
  DEFAULT_ATTACHMENT_LIMITS,
  knownAttachmentLimits,
  loadAttachmentLimits,
} from "@/lib/attachment-limits";

/**
 * Effective attachment limits for composer gating. Returns the built-in
 * defaults synchronously, then re-renders once the backend policy arrives.
 */
export function useAttachmentLimits(): AttachmentLimits {
  const [limits, setLimits] = useState<AttachmentLimits>(
    () => knownAttachmentLimits() ?? DEFAULT_ATTACHMENT_LIMITS,
  );

  useEffect(() => {
    if (knownAttachmentLimits()) return;
    let alive = true;
    loadAttachmentLimits().then((value) => {
      if (alive) setLimits(value);
    });
    return () => {
      alive = false;
    };
  }, []);

  return limits;
}

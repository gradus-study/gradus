// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/reading-api.ts.

export type NormalisedRect = [number, number, number, number];

export type ReadingTextSelector =
  | {
      type: "TextQuoteSelector";
      exact: string;
      prefix?: string;
      suffix?: string;
    }
  | {
      type: "TextPositionSelector";
      start: number;
      end: number;
    };

export interface PdfAnnotationItem {
  annotation_id: string;
  locator: number;
  kind: string;
  color: string;
  quote: string;
  note: string;
  rects: NormalisedRect[];
  selectors?: ReadingTextSelector[];
  author: string;
}

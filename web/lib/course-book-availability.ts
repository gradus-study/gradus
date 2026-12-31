// MIT-licensed project file (not derived from DeepTutor sources).
import type { CourseBook } from "./course-api";

type CourseBookSource = Pick<CourseBook, "document_id" | "kb_name">;

export function findCourseBook(
  courseBooks: readonly CourseBook[],
  source: CourseBookSource,
): CourseBook | undefined {
  if (!source.document_id) return undefined;
  return courseBooks.find(
    (book) =>
      book.document_id === source.document_id &&
      (book.kb_name ?? "") === (source.kb_name ?? ""),
  );
}

export function courseBookUnavailableLabel(
  reason: CourseBook["unavailable_reason"],
  translate: (key: string) => string,
): string {
  if (reason === "revoked") return translate("Shared access revoked");
  if (reason === "deleted") return translate("Deleted");
  if (reason === "unresolved") return translate("Unavailable");
  return "";
}

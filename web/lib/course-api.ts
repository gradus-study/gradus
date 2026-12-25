// MIT-licensed project file (not derived from DeepTutor sources).
import { fetchList } from "@/core/http/try-again";

import { apiFetch, apiUrl } from "./api";
import type { CreateTopicInput, MapModule, MasteryTopic, ModuleInit } from "./learning-api";
import type { components } from "../contracts/generated/api";

export type CourseBook = components["schemas"]["CourseBook"];

/**
 * Course identity REST client (interface v1).
 *
 * The course routes declare no `response_model`, so these shapes are written
 * by hand here rather than generated. Errors keep the backend's
 * `detail.code` (and, for `course_exists`, the existing course), which the
 * shared `ApiError` does not carry.
 *
 * Requests go through the shared `apiFetch(apiUrl(...))` like the rest of
 * `lib/` (auth redirect, `dt_workspace` scope).
 */

export interface Course {
  course_id: string;
  discipline: string;
  discipline_sub: string;
  canonical_name: string;
  aliases: string[];
  path_id: string;
  path_status: string;
  kind: string;
  books: CourseBook[];
  status: string;
  origin: string;
  revision: number;
  created_at: number;
  updated_at: number;
  /** When the one-time outline prompt was shown; null until then. */
  outline_prompted_at: number | null;
}

export type BindingState = "pending" | "bound" | "declined";

export interface Binding {
  binding_id: string;
  session_id: string;
  course_id: string;
  state: BindingState;
  source: string;
  confirmed: boolean;
  origin_turn_id: string;
  created_at: number;
  resolved_at: number | null;
  ended_at: number | null;
}

export interface CourseRef {
  course_id: string;
  canonical_name: string;
  discipline: string;
}

export interface ProposalCandidate extends CourseRef {
  /** Match probability; null when the matcher gave none. */
  p: number | null;
}

export type ProposalKind =
  | "attach_notice"
  | "candidates"
  | "create"
  | "shift"
  | "upgrade";

export type ProposalStatus = "open" | "accepted" | "dismissed" | "superseded";

/** The `tm_course_proposal` object, also the REST `Proposal`. */
export interface Proposal {
  schema: string;
  proposal_id: string;
  session_id: string;
  turn_id: string;
  binding_id: string;
  kind: ProposalKind;
  status: ProposalStatus;
  current: CourseRef | null;
  candidates: ProposalCandidate[];
  suggested_name: string;
  suggested_discipline: string;
  legacy_path_id: string;
  fallback: boolean;
}

export type BindingMode = "resolve" | "correct" | "switch";

export interface CourseSessionView {
  binding: Binding | null;
  course: Course | null;
  proposals: Proposal[];
}

/** A fresh study conversation already filed under one course. */
export interface CourseLearningSession {
  id: string;
  session_id: string;
  title: string;
  created_at: number;
  updated_at: number;
  preferences?: Record<string, unknown>;
}

export interface CourseLearningSessionResult {
  session: CourseLearningSession;
  binding: Binding;
}

export interface CourseLookupResult {
  exact: Course | null;
  alias_hit: Course | null;
  similar: Course[];
}

export interface CreateCourseInput {
  discipline: string;
  discipline_sub?: string;
  canonical_name: string;
  aliases?: string[];
  books?: CourseBook[];
  kind?: string;
  session_id?: string;
  proposal_id?: string;
  adopt_path_id?: string;
}

export interface CreateCourseResult {
  course: Course;
  binding?: Binding;
}

export interface BindingChangeResult {
  binding: Binding;
  backfilled_rows: number;
  mastery_rows_left_on_previous_path: number;
}

export interface CourseNameSuggestion {
  suggested_name: string;
  suggested_discipline: string;
}

/** A rejected course request: `code` is the backend's `detail.code`. */
export class CourseApiError extends Error {
  readonly code: string;
  readonly status: number;
  /** The course a 409 `course_exists` collided with. */
  readonly existing?: Course;

  constructor(code: string, status: number, message: string, existing?: Course) {
    super(message || code);
    this.name = "CourseApiError";
    this.code = code;
    this.status = status;
    this.existing = existing;
  }
}

export function isCourseApiError(error: unknown): error is CourseApiError {
  return error instanceof CourseApiError;
}

/** Fired after a request that changed a conversation's course binding. */
export const COURSE_SESSION_CHANGED_EVENT = "dt:course-session-changed";

/**
 * Fired after the draft itself changed (the learner saved, restored a version,
 * abandoned planning or confirmed creation). The card reloads the draft; the conversation listens
 * so the quiet system line the server appended shows without a page reload.
 */
export const COURSE_DRAFT_CHANGED_EVENT = "dt:course-draft-changed";

export function announceCourseDraftChanged(detail: {
  pathId: string;
  kind: "saved" | "restored" | "abandoned" | "confirmed";
}): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(COURSE_DRAFT_CHANGED_EVENT, { detail }));
}

function announceSessionChange(sessionId: string): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent(COURSE_SESSION_CHANGED_EVENT, { detail: { sessionId } }),
  );
}

async function courseError(response: Response): Promise<CourseApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = undefined;
  }
  const detail =
    body && typeof body === "object" && "detail" in body
      ? (body as { detail: unknown }).detail
      : undefined;
  if (detail && typeof detail === "object") {
    const value = detail as Record<string, unknown>;
    return new CourseApiError(
      typeof value.code === "string" ? value.code : `http_${response.status}`,
      response.status,
      typeof value.message === "string" ? value.message : "",
      value.existing && typeof value.existing === "object"
        ? (value.existing as Course)
        : undefined,
    );
  }
  return new CourseApiError(
    `http_${response.status}`,
    response.status,
    typeof detail === "string" ? detail : response.statusText,
  );
}

async function courseJson<T>(
  path: string,
  init?: RequestInit,
  read: typeof fetchList = apiFetch,
): Promise<T> {
  let response: Response;
  try {
    response = await read(apiUrl(path), init);
  } catch {
    throw new CourseApiError("network_error", 0, "Unable to reach the server");
  }
  if (!response.ok) throw await courseError(response);
  return (await response.json()) as T;
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return courseJson<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

const sessionPath = (sessionId: string) =>
  `/api/courses/sessions/${encodeURIComponent(sessionId)}`;

export function listCourses({
  q = "",
  discipline = "",
  status = "active",
}: { q?: string; discipline?: string; status?: string } = {}): Promise<{
  courses: Course[];
}> {
  const query = new URLSearchParams({ q, discipline, status });
  return courseJson(`/api/courses?${query.toString()}`);
}

export function lookupCourse(body: {
  name: string;
  discipline: string;
}): Promise<CourseLookupResult> {
  return post("/api/courses/lookup", body);
}

export async function createCourse(
  body: CreateCourseInput,
): Promise<CreateCourseResult> {
  const result = await post<CreateCourseResult>("/api/courses", body);
  if (body.session_id) announceSessionChange(body.session_id);
  return result;
}

/**
 * "continue learning" with no existing study conversation.
 *
 * The server creates the session and binds it through the same course-binding path the sidebar
 * uses, so the planning conversation is left untouched. The new session is announced so the
 * sidebar and "My learning" read it immediately.
 */
export async function createCourseLearningSession(
  courseId: string,
  mode: "study" | "review" = "study",
): Promise<CourseLearningSessionResult> {
  const result = await post<CourseLearningSessionResult>(
    `/api/courses/${encodeURIComponent(courseId)}/sessions`,
    { mode },
  );
  announceSessionChange(result.session.session_id);
  announceCoursesChanged();
  return result;
}

export function suggestCourseName(body: {
  session_id?: string;
  proposal_id?: string;
  legacy_path_id?: string;
}): Promise<CourseNameSuggestion> {
  return post("/api/courses/suggest-name", body);
}

export function getCourseSession(sessionId: string): Promise<CourseSessionView> {
  return courseJson(sessionPath(sessionId), { cache: "no-store" });
}

export async function putCourseBinding(
  sessionId: string,
  body: { course_id: string; mode: BindingMode | string; proposal_id?: string },
): Promise<BindingChangeResult> {
  const result = await courseJson<BindingChangeResult>(sessionPath(sessionId), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  announceSessionChange(sessionId);
  return result;
}

export async function declineCourse(
  sessionId: string,
  body: { proposal_id?: string } = {},
): Promise<{ binding: Binding }> {
  const result = await post<{ binding: Binding }>(
    `${sessionPath(sessionId)}/decline`,
    body,
  );
  announceSessionChange(sessionId);
  return result;
}

/**
 * "remove from course". The binding ends as declined, so the
 * next turn runs unbound; recorded learning data stays. Idempotent; refused
 * with `turn_running` while a turn of the conversation runs.
 */
export async function unbindCourse(sessionId: string): Promise<{
  unbound: boolean;
  previous_course_id: string | null;
  binding: Binding | null;
}> {
  const result = await post<{
    unbound: boolean;
    previous_course_id: string | null;
    binding: Binding | null;
  }>(`${sessionPath(sessionId)}/unbind`);
  announceSessionChange(sessionId);
  return result;
}

export async function dismissCourseProposal(
  sessionId: string,
  proposalId: string,
): Promise<{ proposal: Proposal }> {
  const result = await post<{ proposal: Proposal }>(
    `${sessionPath(sessionId)}/proposals/${encodeURIComponent(proposalId)}/dismiss`,
  );
  announceSessionChange(sessionId);
  return result;
}

export function markCourseOutlinePrompted(
  courseId: string,
): Promise<{ course: Course }> {
  return post(`/api/courses/${encodeURIComponent(courseId)}/outline-prompted`);
}

/**
 * Fired after a course itself changed (renamed, archived, restored), so lists
 * that show courses read them again. The sidebar's course map listens to the
 * same event as a binding change.
 */
export function announceCoursesChanged(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(COURSE_SESSION_CHANGED_EVENT, { detail: {} }));
}

/**
 * Rename a course. `revision` is the one the caller shows; a stale one is
 * refused (409), as is a name another course already has (`course_exists`).
 */
export async function renameCourse(
  courseId: string,
  revision: number,
  name: string,
): Promise<{ course: Course }> {
  const result = await courseJson<{ course: Course }>(`/api/courses/${encodeURIComponent(courseId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, canonical_name: name }),
  });
  announceCoursesChanged();
  return result;
}

/**
 * Archive a course. It leaves the sidebar and "My learning";
 * its conversations and learning data stay, and its conversations can still
 * be continued. Idempotent.
 */
export async function archiveCourse(courseId: string): Promise<{ course: Course }> {
  const result = await post<{ course: Course }>(`/api/courses/${encodeURIComponent(courseId)}/archive`);
  announceCoursesChanged();
  return result;
}

/** Bring an archived course back. Idempotent. */
export async function restoreCourse(courseId: string): Promise<{ course: Course }> {
  const result = await post<{ course: Course }>(`/api/courses/${encodeURIComponent(courseId)}/restore`);
  announceCoursesChanged();
  return result;
}

/**
 * The learner confirms the course draft (designing -> final).
 * A draft without an outline is refused with `mode_not_applicable`.
 *
 * Confirming leaves planning, which is what the sidebar's course map and "My learning" render
 * (`shell.planning` until `path_status` is final), so the lists read the course again — the same
 * announcement rename/archive/restore make.
 */
export async function confirmCourse(courseId: string): Promise<{ course: Course }> {
  const result = await post<{ course: Course }>(
    `/api/courses/${encodeURIComponent(courseId)}/confirm`,
  );
  announceCoursesChanged();
  return result;
}

/** Candidate groups; other library purposes may add more. */
export type CourseDraftGroupId =
  | "textbook"
  | "exercise"
  | "lecture"
  | "standard"
  | "upload"
  | (string & {});

/** One matched material on the draft card. */
export interface CourseDraftCandidate {
  id: string;
  group: CourseDraftGroupId;
  kb_id?: string;
  kb_name: string;
  title: string;
  source_kind: "file" | "knowledge_base" | string;
  source_id: string;
  /** Document kind for per-document candidates (e.g. `"note"` for lecture notes). */
  document_kind?: string;
  recommended: boolean;
  checked: boolean;
  /** Attached as a topic source (after the first outline, checked means attached). */
  attached?: boolean;
  document_count?: number;
  authors?: string[];
  authors_et_al?: boolean;
}

export interface CourseDraft {
  path_id: string;
  path_revision: number;
  course: {
    course_id: string;
    canonical_name: string;
    discipline: string;
    path_status: "draft" | "designing" | "final" | string;
    books: CourseBook[];
    revision: number;
  } | null;
  outline: MapModule[];
  groups: { group: CourseDraftGroupId; candidates: CourseDraftCandidate[] }[];
  /** Every non-goal topic source; `candidate_id` is null for wizard books and other additions. */
  attached: {
    id: string;
    kind: string;
    source_id: string;
    kb_id?: string;
    kb_name?: string;
    label: string;
    candidate_id: string | null;
    available: boolean;
    authors?: string[];
    authors_et_al?: boolean;
  }[];
  /** "jev" once JEV answers decided the recommendations, else "rules". */
  ranker?: "jev" | "rules" | string;
  /** Append-only draft versions, oldest first; the last one is current. */
  versions?: CourseDraftVersion[];
  /** The current version number (0 before the first version exists). */
  version?: number;
  /** Whether the current version is the learner's own save ("vN · 已修改"). */
  user_modified?: boolean;
}

/** The outline as a version stores it. */
export interface CourseDraftSnapshotModule {
  id: string;
  name: string;
  objective: string;
  order: number;
  knowledge_points: {
    id: string;
    name: string;
    type: string;
    /** Optional “what the learner can do” sentence; absent until the API stores it. */
    can_do?: string;
    kind?: string;
    weight?: string;
    mode?: string;
    prerequisite_ids?: string[];
    topic_source_ids?: string[];
  }[];
}

/** Everything a version restores — name, outline, attached materials. */
export interface CourseDraftSnapshot {
  name: string;
  outline: CourseDraftSnapshotModule[];
  sources: {
    id: string;
    kind: string;
    source_id: string;
    label: string;
    available: boolean;
    metadata?: Record<string, string>;
  }[];
}

export interface CourseDraftVersion {
  version: number;
  author: "ai" | "user" | string;
  summary: string;
  created_at: number;
  current: boolean;
  /** The list endpoint omits snapshot bodies; fetch one version to get its snapshot. */
  snapshot?: CourseDraftSnapshot;
}

/**
 * Save the draft's outline. `baseRevision` is the path revision the card shows;
 * the server answers 409 when the outline changed meanwhile.
 *
 * The draft page adds `editSummary` (the learner's own save line, kept as a
 * version and as one notice in `sessionId`) and `sessionId`.
 */
export function saveCourseDraftOutline(
  pathId: string,
  modules: ModuleInit[],
  baseRevision: number,
  options: { editSummary?: string; sessionId?: string | null } = {},
): Promise<unknown> {
  return courseJson(`/api/mastery-paths/topics/${encodeURIComponent(pathId)}/map`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      modules,
      base_revision: baseRevision,
      ...(options.editSummary ? { edit_summary: options.editSummary } : {}),
      ...(options.sessionId ? { session_id: options.sessionId } : {}),
    }),
  });
}

/** Restore an old draft; the restore is appended as a new version. */
export function restoreCourseDraftVersion(
  pathId: string,
  version: number,
  sessionId?: string | null,
): Promise<CourseDraft> {
  return courseJson(`${draftPath(pathId)}/versions/${version}/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(sessionId ? { session_id: sessionId } : {}),
  });
}

/** Give up planning. The course and its path go; the conversation stays. */
export function abandonCourseDraft(
  pathId: string,
  sessionId?: string | null,
): Promise<{ abandoned: boolean; path_id: string; course_id: string }> {
  return courseJson(`${draftPath(pathId)}/abandon`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(sessionId ? { session_id: sessionId } : {}),
  });
}

/** Take one attached material off the course. */
export function removeCourseDraftSource(pathId: string, sourceId: string): Promise<CourseDraft> {
  return courseJson(`${draftPath(pathId)}/sources/${encodeURIComponent(sourceId)}`, {
    method: "DELETE",
  });
}

/** Attach a library book to the course draft when it was picked outside the draft candidates. */
export function addCourseDraftSource(
  pathId: string,
  book: { kb_id: string; document_key: string; title?: string },
): Promise<CourseDraft> {
  return courseJson(`${draftPath(pathId)}/sources`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(book),
  });
}

export interface ReadableLibraryBook {
  kb_id: string;
  kb_name: string;
  document_key: string;
  title: string;
  edition: string;
  authors?: string[];
  authors_et_al?: boolean;
  page_count?: number | null;
  status?: string;
}

const CATALOG_PAGE_LIMIT = 200;
const CATALOG_SCAN_LIMIT = 5000;

const UNKEYED_OCR_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  failed: "Failed",
};

/**
 * List books and lecture notes across every knowledge base the current learner may read.
 * Uses the learner-accessible `/api/kb-catalog/books` endpoint (unlike the admin-only `/api/question-bank/books`).
 */
export async function listReadableLibraryBooks(): Promise<ReadableLibraryBook[]> {
  const books: ReadableLibraryBook[] = [];
  const seen = new Set<string>();
  let offset = 0;
  while (offset < CATALOG_SCAN_LIMIT) {
    const params = new URLSearchParams({
      limit: String(CATALOG_PAGE_LIMIT),
      offset: String(offset),
    });
    for (const kind of ["book", "manual", "note", "paper", "other", "unknown"]) {
      params.append("kind", kind);
    }
    const payload = await courseJson<{
      items?: {
        book_id?: string;
        kb_id?: string;
        kb_name?: string;
        document_key?: string | null;
        file_name?: string;
        title?: string;
        edition?: string | null;
        authors?: string[] | null;
        authors_et_al?: boolean | null;
        page_count?: number | null;
        ocr?: { state?: string | null } | null;
      }[];
      total?: number;
    }>(`/api/kb-catalog/books?${params.toString()}`, { cache: "no-store" }, fetchList);
    const items = Array.isArray(payload.items) ? payload.items : [];
    for (const item of items) {
      if (typeof item.kb_id !== "string" || !item.kb_id) continue;
      if (typeof item.kb_name !== "string" || !item.kb_name) continue;
      const documentKey = typeof item.document_key === "string" ? item.document_key : "";
      const fallbackId = item.book_id || item.file_name || item.title || "";
      const dedupeKey = documentKey
        ? `${item.kb_id}\0${documentKey}`
        : `${item.kb_id}\0\0${fallbackId}`;
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      const ocrState = typeof item.ocr?.state === "string" ? item.ocr.state.toLowerCase() : "";
      books.push({
        kb_id: item.kb_id,
        kb_name: item.kb_name,
        document_key: documentKey,
        title:
          typeof item.title === "string" && item.title
            ? item.title
            : documentKey || (typeof item.file_name === "string" ? item.file_name : ""),
        edition: typeof item.edition === "string" ? item.edition : "",
        authors: Array.isArray(item.authors)
          ? item.authors.filter((author): author is string => typeof author === "string")
          : undefined,
        authors_et_al: item.authors_et_al === true,
        page_count: typeof item.page_count === "number" ? item.page_count : null,
        status: documentKey ? undefined : (UNKEYED_OCR_STATUS_LABELS[ocrState] ?? "Processing"),
      });
    }
    offset += items.length;
    const total = Number(payload.total);
    if (!items.length || (Number.isFinite(total) && offset >= total)) break;
  }
  return books;
}

const draftPath = (pathId: string) =>
  `/api/mastery-paths/topics/${encodeURIComponent(pathId)}/draft`;

/** The draft card beside the outline conversation. */
export function fetchCourseDraft(pathId: string): Promise<CourseDraft> {
  return courseJson(draftPath(pathId), { cache: "no-store" });
}

/** One version with its snapshot; the draft list carries only the metadata. */
export function fetchCourseDraftVersion(
  pathId: string,
  version: number,
): Promise<CourseDraftVersion> {
  return courseJson(`${draftPath(pathId)}/versions/${version}`, { cache: "no-store" });
}

/** The JEV rerank runs only here; the draft GET just reads the cache. */
export function rerankCourseDraft(pathId: string): Promise<CourseDraft> {
  return courseJson(`${draftPath(pathId)}/rerank`, { method: "POST" });
}

/** Checking adds the material to the course, unchecking removes it. */
export function setCourseDraftCandidate(
  pathId: string,
  candidateId: string,
  checked: boolean,
): Promise<CourseDraft> {
  return courseJson(`${draftPath(pathId)}/candidates/${encodeURIComponent(candidateId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ checked }),
  });
}

/**
 * Create a topic together with its new course (the topic is the
 * course's path). Errors keep the course codes (`course_exists` with the
 * existing course, `invalid_course_input`).
 */
export async function createCourseTopic(
  input: CreateTopicInput & { course: NonNullable<CreateTopicInput["course"]> },
): Promise<MasteryTopic & { course?: Course }> {
  const response = await apiFetch(apiUrl("/api/mastery-paths/topics"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  if (!response.ok) throw await courseError(response);
  return (await response.json()) as MasteryTopic & { course?: Course };
}

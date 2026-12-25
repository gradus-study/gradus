// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/chat/home/AskUserOptions.tsx.
/** The card of a question the tutor stops to ask, read from the events of its answer. */
import { decodeEscapedUnicodeForDisplay } from "../answer/markdown-display";
import type { StreamEvent } from "./protocol";

/**
 * v3 ``ask_user`` payload. Mirrors ``deeptutor.tools.ask_user.AskUserPayload``.
 *
 * Every question is rendered as one tab on the card (labelled by its
 * short ``header`` when present); the user can switch between tabs
 * freely, answer each (or skip), and submit once via the footer
 * "Submit answers" button. Options carry a short ``label`` plus an
 * optional ``description`` explaining what picking it implies —
 * mirroring Claude Code's ``AskUserQuestion``. The frontend always
 * carries the v3 shape internally — legacy payloads (plain-string
 * options, single-question) are normalised at extraction time.
 */
export interface AskUserOption {
  label: string;
  description: string | null;
}

export interface AskUserQuestion {
  id: string;
  prompt: string;
  header: string | null;
  multi_select: boolean;
  options: AskUserOption[];
  allow_free_text: boolean;
  placeholder: string | null;
}

export interface AskUserPayload {
  intro: string | null;
  questions: AskUserQuestion[];
}

export interface AskUserAnswer {
  questionId: string;
  /** Empty string = skipped / no answer. */
  text: string;
}

/**
 * Bundled data the chat surface reads from an assistant message's
 * event stream. Always returned together so the card can render in
 * either ``interactive`` (still waiting on user) or ``resolved``
 * (read-only Q&A summary) mode without losing its place in chat
 * history. Returns ``null`` only when the message has no ``ask_user``
 * tool result at all.
 */
export interface AskUserCardData {
  payload: AskUserPayload;
  /** Present when the user has submitted; ``null`` while still pending. */
  answers: AskUserAnswer[] | null;
  resolved: boolean;
  /** The turn that asked, when its events say so. */
  turnId?: string;
  /**
   * The model is still writing this call's arguments: the card is a preview
   * built from partial JSON (``ask_user_draft`` events) and its options may
   * still be half a word long. It renders read-only until the dispatched
   * ``tool_result`` replaces it with the real payload — answering a question
   * that is not finished being asked would submit against a card the backend
   * has never seen.
   */
  streaming?: boolean;
}

/**
 * A preview and its dispatched call agree on this identity. Responses-API
 * calls are dispatched under ``"<call id>|<output item id>"`` while the
 * argument deltas that built the preview only ever carry the call id, so the
 * suffix is dropped on both sides.
 */
export function askUserCallKey(id: string | null): string | null {
  if (!id) return null;
  const [callId] = id.split("|", 1);
  return callId || null;
}

export const turnOf = ({ turn_id: turnId }: StreamEvent) => (turnId ? { turnId } : {});

/**
 * The card preview an ``ask_user_draft`` event carries, if it has one.
 *
 * Emitted by the backend while the model writes the call's arguments, so the
 * card can appear with its intro and grow its options in place rather than
 * landing whole after a silent pause. Returns the payload plus the call it
 * previews, so the dispatched result can replace the right card.
 */
export function readAskUserDraft(
  event: StreamEvent,
): { payload: AskUserPayload; callKey: string | null } | null {
  if (event.type !== "progress") return null;
  const meta = (event.metadata ?? {}) as Record<string, unknown>;
  const draft = meta.ask_user_draft;
  if (!draft || typeof draft !== "object") return null;
  const payload = normaliseAskUserPayload(draft, { allowNoQuestions: true });
  if (!payload) return null;
  return {
    payload,
    callKey: askUserCallKey(
      typeof meta.draft_call_id === "string" ? meta.draft_call_id : null,
    ),
  };
}

/**
 * Read the ``ask_user`` card data from an assistant message's events.
 *
 * Walks the events forward (oldest first) so multiple ``ask_user``
 * calls within one turn render as separate Q&A summaries in order.
 * Today only the *latest* unresolved card is interactive; older ones
 * are forced into resolved mode by the corresponding ``progress``
 * event carrying ``ask_user_resolved=true`` (and ideally
 * ``ask_user_tool_call_id``, used to match resolutions to the right
 * question card).
 *
 * Returns the most-recent card so the caller renders one. (Past turns
 * with multiple ask_user calls collapse to the last one — surfacing
 * every one would clutter chat history; the rest are visible in the
 * underlying tool-trace view anyway.)
 */
export function extractAskUserPayload(
  events: StreamEvent[] | undefined,
  /**
   * ``streaming`` is the turn's state. A card the model was still writing is
   * only offered while that turn is running: once it has settled, a preview
   * that never became a dispatched call is a card nobody can answer. See
   * ``extractMessageSegments``, which drops such a segment for the same
   * reason.
   */
  { streaming = false }: { streaming?: boolean } = {},
): AskUserCardData | null {
  if (!events || events.length === 0) return null;

  let latest: {
    payload: AskUserPayload;
    turn: { turnId?: string };
    toolCallId: string | null;
    streaming?: boolean;
  } | null = null;
  let resolution: {
    toolCallId: string | null;
    answers: AskUserAnswer[];
    text: string;
  } | null = null;

  for (const event of events) {
    const meta = (event.metadata ?? {}) as Record<string, unknown>;
    if (event.type === "tool_result") {
      const toolMetadata = meta.tool_metadata;
      if (!toolMetadata || typeof toolMetadata !== "object") continue;
      const askUser = (toolMetadata as Record<string, unknown>).ask_user;
      const normalised = normaliseAskUserPayload(askUser);
      if (!normalised) continue;
      latest = {
        payload: normalised,
        turn: turnOf(event),
        toolCallId:
          (event as { tool_call_id?: string }).tool_call_id ??
          (typeof meta.tool_call_id === "string" ? meta.tool_call_id : null),
      };
      resolution = null;
      continue;
    }
    const draft = streaming ? readAskUserDraft(event) : null;
    if (draft) {
      // A preview only ever stands in for a card that has not been
      // dispatched yet; the real result overwrites it above.
      latest = {
        payload: draft.payload,
        turn: turnOf(event),
        toolCallId: draft.callKey,
        streaming: true,
      };
      resolution = null;
      continue;
    }
    if (event.type === "progress" && meta.ask_user_resolved) {
      const answersRaw = Array.isArray(meta.answers)
        ? (meta.answers as unknown[])
        : [];
      resolution = {
        toolCallId:
          typeof meta.ask_user_tool_call_id === "string"
            ? meta.ask_user_tool_call_id
            : null,
        answers: answersRaw
          .map((entry) => {
            if (!entry || typeof entry !== "object") return null;
            const obj = entry as Record<string, unknown>;
            const qid = String(obj.questionId || obj.id || "").trim();
            if (!qid) return null;
            return { questionId: qid, text: String(obj.text || "") };
          })
          .filter((a): a is AskUserAnswer => a !== null),
        text:
          typeof meta.reply_preview === "string"
            ? (meta.reply_preview as string)
            : "",
      };
    }
  }

  if (!latest) return null;

  if (
    resolution &&
    (resolution.toolCallId === latest.toolCallId || latest.toolCallId === null)
  ) {
    const answers =
      resolution.answers.length > 0
        ? resolution.answers
        : // Legacy flat-text resolution: backfill as a single synthetic
          // answer attached to the (first) question so the resolved view
          // still has something to display.
          latest.payload.questions.length > 0
          ? [
              {
                questionId: latest.payload.questions[0].id,
                text: resolution.text || "",
              },
            ]
          : [];
    return { payload: latest.payload, answers, resolved: true, ...latest.turn };
  }

  return {
    payload: latest.payload,
    answers: null,
    resolved: false,
    streaming: latest.streaming ?? false,
    ...latest.turn,
  };
}

/**
 * Decode dense JSON unicode escapes before the card paints learner-facing
 * copy. Markdown already does this; ask_user prompts are plain text and used
 * to leak ``\\u300c...`` stems (#973).
 */
function displayText(value: string): string {
  return decodeEscapedUnicodeForDisplay(value);
}

/**
 * One option: v3 emits ``{label, description}`` objects; v2 payloads
 * stored in older sessions carry plain strings. Both normalise to the
 * object shape.
 */
function normaliseOption(raw: unknown): AskUserOption | null {
  if (raw && typeof raw === "object") {
    const o = raw as Record<string, unknown>;
    const label = displayText(String(o.label ?? "").trim());
    if (!label) return null;
    const description =
      typeof o.description === "string" && o.description.trim()
        ? displayText(o.description.trim())
        : null;
    return { label, description };
  }
  const label = displayText(String(raw ?? "").trim());
  return label ? { label, description: null } : null;
}

export function normaliseAskUserPayload(
  raw: unknown,
  /**
   * ``allowNoQuestions`` keeps a payload whose questions have not arrived
   * yet. Only a streaming preview passes it: the intro is the first thing
   * the model writes, so honouring it puts the card on screen while the
   * options are still being typed into it. A dispatched call always has at
   * least one question and is rejected without one, as before.
   */
  { allowNoQuestions = false }: { allowNoQuestions?: boolean } = {},
): AskUserPayload | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;

  // v2/v3 shape: ``{intro?, questions: [...]}``
  if (Array.isArray(obj.questions)) {
    const questions: AskUserQuestion[] = [];
    for (const item of obj.questions) {
      if (!item || typeof item !== "object") continue;
      const q = item as Record<string, unknown>;
      const prompt = displayText(String(q.prompt ?? q.question ?? "").trim());
      if (!prompt) continue;
      const optionsRaw = Array.isArray(q.options) ? q.options : [];
      questions.push({
        id: String(q.id || `q${questions.length + 1}`),
        prompt,
        header:
          typeof q.header === "string" && q.header.trim()
            ? displayText(q.header.trim())
            : null,
        multi_select: Boolean(q.multi_select ?? q.multiSelect),
        options: optionsRaw
          .map(normaliseOption)
          .filter((o): o is AskUserOption => o !== null),
        allow_free_text: q.allow_free_text === false ? false : true,
        placeholder:
          typeof q.placeholder === "string" && q.placeholder.trim()
            ? displayText((q.placeholder as string).trim())
            : null,
      });
    }
    const intro =
      typeof obj.intro === "string" && obj.intro.trim()
        ? displayText((obj.intro as string).trim())
        : null;
    if (questions.length === 0 && !(allowNoQuestions && intro)) return null;
    return { intro, questions };
  }

  // Legacy single-question shape from before the multi-question refactor.
  const prompt = displayText(String(obj.question ?? "").trim());
  if (!prompt) return null;
  const optionsRaw = Array.isArray(obj.options) ? obj.options : [];
  return {
    intro: null,
    questions: [
      {
        id: "q1",
        prompt,
        header: null,
        multi_select: false,
        options: optionsRaw
          .map(normaliseOption)
          .filter((o): o is AskUserOption => o !== null),
        allow_free_text: true,
        placeholder: null,
      },
    ],
  };
}

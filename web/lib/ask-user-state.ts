// Modified by the Gradus project, 2026.
export * from "@/core/turn/ask-user-state";

/**
 * Shown when a reply could not be delivered — the turn that asked the
 * question is gone: it was stopped, or the backend has restarted since.
 *
 * One string, three surfaces: the question card renders it inline, the
 * mastery and reading composers raise it as a toast. Keeping it here keeps
 * them saying the same thing, and keeps a single key in the locale files.
 */
export const REPLY_NOT_DELIVERED =
  "This question has ended, so your answer was not sent. You can carry on in the box below.";

/** A mastery question outlives its turn, so an answer that did not go out can be sent again. */
export const MASTERY_ANSWER_NOT_SENT =
  "Your answer was not sent. The question is still open, so please try again.";

/**
 * Shown when a composer's reply was refused and re-sent as a new message.
 *
 * The composers used to raise {@link REPLY_NOT_DELIVERED} instead and stop,
 * which discarded what the user had typed — while telling them to do the one
 * thing the composer was refusing to do. They now fall through to an ordinary
 * message, so the honest report is that the text went somewhere, just not to
 * the question.
 *
 * The card keeps {@link REPLY_NOT_DELIVERED}: its own Submit really has
 * nowhere to send an answer, and it has no composer to fall through to.
 */
export const REPLY_SENT_AS_NEW_MESSAGE =
  "That question is no longer waiting for an answer, so this was sent as a new message.";

// MIT-licensed project file (not derived from DeepTutor sources).

import { StateEffect, StateField } from "@codemirror/state";
import { ViewPlugin, type EditorView } from "@codemirror/view";

/**
 * Whether the user is inside an IME composition.
 *
 * CodeMirror already defers key handling while composing, but decorations are
 * rebuilt on every transaction — and composition text lands in the document as
 * it is typed. Rebuilding the math widgets mid-composition moves the text under
 * the candidate window. This field lets our decorations freeze for the
 * composition and rebuild once it ends.
 */
export const setImeComposition = StateEffect.define<boolean>();

export const imeCompositionField = StateField.define<boolean>({
  create: () => false,
  update(composing, transaction) {
    for (const effect of transaction.effects) {
      if (effect.is(setImeComposition)) return effect.value;
    }
    return composing;
  },
});

/** True while this transaction starts, continues, or ends a composition. */
export function transactionStartsComposing(transaction: {
  startState: { field: (field: StateField<boolean>, required?: false) => boolean | undefined };
  effects: readonly StateEffect<unknown>[];
}): boolean {
  if (transaction.startState.field(imeCompositionField, false)) return true;
  return transaction.effects.some(
    (effect) => effect.is(setImeComposition) && effect.value === true,
  );
}

export const imeCompositionObserver = ViewPlugin.fromClass(
  class {
    timer: ReturnType<typeof setTimeout> | null = null;

    clearTimers() {
      if (this.timer !== null) clearTimeout(this.timer);
      this.timer = null;
    }

    release(view: EditorView) {
      if (!view.state.field(imeCompositionField, false)) return;
      this.clearTimers();
      this.timer = setTimeout(() => {
        this.timer = null;
        view.dispatch({ effects: setImeComposition.of(false) });
      }, 0);
    }

    destroy() {
      this.clearTimers();
    }
  },
  {
    eventHandlers: {
      compositionstart(_event, view) {
        this.clearTimers();
        view.dispatch({ effects: setImeComposition.of(true) });
        return false;
      },
      compositionend(_event, view) {
        // WebKit's final input is still pending. Wait for a later
        // non-composing input/key event before rebuilding decorations.
        this.clearTimers();
        return false;
      },
      blur(_event, view) {
        this.release(view);
        return false;
      },
      keydown(event, view) {
        if (
          (event as KeyboardEvent).isComposing === false &&
          !view.composing
        ) {
          this.release(view);
        }
        return false;
      },
      beforeinput(event, view) {
        if (
          (event as InputEvent).isComposing === false &&
          !view.composing
        ) {
          this.release(view);
        }
        return false;
      },
      input(event, view) {
        if (
          (event as InputEvent).isComposing === false &&
          !view.composing
        ) {
          this.release(view);
        }
        return false;
      },
    },
  },
);

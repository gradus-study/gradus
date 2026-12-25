// MIT-licensed project file (not derived from DeepTutor sources).
/** A conversation takes one turn at a time. When the student goes on in one version while the turn
 *  of another still runs, that turn is stopped first. */
import type { Conversations } from "./conversation-reducer";
import { selectPathTo } from "./message-branches";
import type { TurnActions } from "./turn-actions";
import type { TurnConnections } from "./turn-connections";
import type { TurnQueue } from "./turn-queue";
import type { TurnReport } from "./turn-report";
import { hasTurn, isLastRowInView, messagesInView } from "./versions";

export interface TurnRoomOptions {
  conversations: Conversations;
  connections: Pick<TurnConnections, "hasUnreportedEnd">;
  queue: Pick<TurnQueue, "holdDuring">;
  endTurn: TurnActions["endTurn"];
  report: TurnReport;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
}

export interface TurnRoom {
  /** Stop the turn of another version of the open conversation, and wait until it is over.
   *  Undefined when there is none. True: the version that was on screen is there again and can go
   *  on. False: it cannot, or the student has gone to another conversation.
   *  `hasWords`: the student has written something for it. */
  make(hasWords: boolean): Promise<boolean> | undefined;
  /** Do `work` once no other version is in the way, at once when none is. */
  whenFree<R>(work: () => Promise<R>, otherwise: R, hasWords?: boolean): Promise<R>;
  /** Something has changed: a turn may be over. */
  look(): void;
  /** The account has changed, or the page is gone. */
  reset(): void;
}

/** From the student's click to the end of the other turn. */
const STOP_LIMIT_MS = 15_000;

export function createTurnRoom(options: TurnRoomOptions): TurnRoom {
  const { conversations, connections, queue, endTurn, report, generation } = options;
  const making = new Map<string, Promise<boolean>>();
  const watchers = new Set<() => void>();

  /** A new conversation gets another key when the server has it. */
  const find = (key: string) => {
    const { sessions } = conversations.get();
    return sessions[key] ?? Object.values(sessions).find((session) => session.boundFromKey === key);
  };
  const isOver = (key: string) => {
    const session = find(key);
    return !session || (!hasTurn(session) && !connections.hasUnreportedEnd(session.key));
  };

  async function stopOther(key: string, hasWords: boolean): Promise<boolean> {
    const asked = generation();
    const { messages, selectedBranches } = find(key)!;
    const tip = messagesInView({ messages, selectedBranches }).at(-1)?.id;
    let isLate = false;
    const until = (isTrue: () => boolean) => new Promise<void>((resolve) => {
      const watcher = () => {
        if (!isTrue() && !isLate && asked === generation()) return;
        watchers.delete(watcher);
        resolve();
      };
      watchers.add(watcher);
      watcher();
    });
    const timer = setTimeout(() => {
      isLate = true;
      look();
    }, STOP_LIMIT_MS);
    try {
      // Only a turn that the server has named can be stopped there.
      await until(() => isOver(key) || Boolean(find(key)?.activeTurnId));
      const session = find(key);
      if (asked === generation() && session?.activeTurnId && hasTurn(session)) {
        let isAnswered = false;
        void endTurn(session.key).then((hasEnded) => {
          isAnswered = true;
          // Without a confirmation the turn goes on, and waiting does not help.
          if (!hasEnded && !isOver(key)) isLate = true;
          look();
        });
        await until(() => isAnswered || isOver(key));
      }
      await until(() => isOver(key));
    } finally {
      clearTimeout(timer);
    }
    const now = find(key);
    if (asked !== generation() || !now || conversations.get().selectedKey !== now.key) return false;
    if (isLate || !isOver(key) || (tip !== undefined && !now.messages.some(({ id }) => id === tip))) {
      report.onProblem({ code: "otherVersionNotStopped", hasWords });
      return false;
    }
    // What the student sends now goes where they were when they sent it.
    if (tip !== undefined && messagesInView(now).at(-1)?.id !== tip) {
      const chosen = selectPathTo(now.messages, now.selectedBranches, tip);
      conversations.step(() => {
        for (const [parentKey, childId] of Object.entries(chosen)) {
          if (now.selectedBranches[parentKey] !== childId) {
            conversations.dispatch({ type: "SET_SELECTED_BRANCH", key: now.key, parentKey, childId });
          }
        }
      });
    }
    return true;
  }

  function make(hasWords: boolean): Promise<boolean> | undefined {
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    if (!key || !session) return undefined;
    const running = making.get(key);
    if (running) return running;
    if (isOver(key) || isLastRowInView(session)) return undefined;
    const made: Promise<boolean> = queue.holdDuring(() => stopOther(key, hasWords)).finally(() => {
      // Another account can have the same conversation key by now.
      if (making.get(key) === made) making.delete(key);
    });
    making.set(key, made);
    return made;
  }

  const look = () => [...watchers].forEach((watcher) => watcher());

  return {
    make,
    whenFree(work, otherwise, hasWords = false) {
      const made = make(hasWords);
      if (!made) return work();
      return queue.holdDuring(async () => {
        if (!await made) return otherwise;
        const { selectedKey, sessions } = conversations.get();
        // Something else that waited for the same has gone first.
        return selectedKey && sessions[selectedKey]?.isStreaming ? otherwise : work();
      });
    },
    look,
    reset() {
      making.clear();
      look();
    },
  };
}

// MIT-licensed project file (not derived from DeepTutor sources).
// What the smallest page needs of `createChat`. Only the types are checked: a change that makes such
// a page impossible to write does not compile.
import type { Chat } from "../../core/turn/chat";
import type { AskUserAnswer } from "../../core/turn/ask-user-card";
import type { MessageAttachment } from "../../core/turn/attachments";
import type { Message } from "../../core/turn/messages";

/** The page puts these on screen, in its own way. */
interface Screen {
  text: string;
  files: MessageAttachment[];
  title(text: string): void;
  loading(): void;
  /** With a way to try again. */
  unavailable(retry: () => void): void;
  /** With a way to go to a new conversation. */
  accountChanged(): void;
  student(
    message: Message, draft: string | undefined, on: {
      save(words: string): Promise<boolean>; cancel(): void; go(version: number): void;
      sendAgain(): void; drop(): void;
    },
  ): void;
  answerText(text: string, isWriting: boolean): void;
  tutorAsks(prompts: string[], reply: (answers: AskUserAnswer[]) => Promise<string>): void;
  practice(prompt: string, answer: (text: string) => Promise<boolean>): void;
  waiting(text: string, takeBack: () => void): void;
  /** Beside the composer: these have to be added again. None are named when all are too large. */
  filesRefused(names: string[]): void;
  /** Beside the composer: what is in it takes the place of this question. With a way to drop
   *  that. */
  rewording(question: string | undefined, drop: () => void): void;
  buttons(on: { again?: () => void; stop?: () => void }): void;
  address(id: string): void;
}

export function showConversation(chat: Chat, screen: Screen, id?: string) {
  const talk = id ? chat.open(id) : chat.start();

  function drawMessages() {
    const { unsentEdit } = talk.status.get();
    for (const message of talk.messages.get()) {
      const { key } = message;
      if (message.from === "student") {
        screen.student(message, unsentEdit?.key === key ? unsentEdit.text : undefined, {
          save: (words) => talk.editQuestion(key, words), cancel: talk.forgetEdit,
          go: talk.showVersion, sendAgain: () => void talk.sendUnsent(key),
          drop: () => void talk.discardUnsent(key),
        });
      } else {
        for (const part of message.parts) {
          if (part.kind === "text") screen.answerText(part.text, message.state === "writing");
          if (part.kind === "question") {
            screen.tutorAsks(part.card.questions.map(({ prompt }) => prompt),
              (answers) => talk.replyToTutor(part.card, answers));
          }
          if (part.kind === "practice") {
            screen.practice(part.question.prompt,
              (text) => talk.answerPractice(part.question.questionId, text));
          }
        }
      }
    }
  }
  function drawStatus() {
    const status = talk.status.get();
    screen.title(status.title);
    if (status.phase === "loading") screen.loading();
    if (status.phase === "accountChanged") screen.accountChanged();
    if (status.phase === "unavailable" && id) screen.unavailable(() => void chat.open(id));
    for (const { id: waitingId, text } of status.waiting) {
      screen.waiting(text, () => talk.takeBack(waitingId));
    }
    screen.buttons({
      ...(status.canAnswerAgain ? { again: () => void talk.answerAgain() } : {}),
      ...(["sending", "answering", "waitingForStudent"].includes(status.phase)
        ? { stop: () => void talk.stop() } : {}),
    });
    screen.rewording(talk.messages.get().find(({ key }) => key === status.rewording)?.text,
      talk.forgetEdit);
    if (status.returned) {
      const { text, files, refused } = status.returned;
      // The student may have written something else by now.
      screen.text = [screen.text, text].filter(Boolean).join("\n\n");
      screen.files = [...screen.files, ...files];
      if (refused) screen.filesRefused(refused);
      talk.tookReturned();
    }
    // Only the address changes: this is the same conversation.
    if (status.id && !id) screen.address(status.id);
  }
  // A draft in `unsentEdit` can come or go while the messages stay as they are.
  const draw = () => {
    drawMessages();
    drawStatus();
  };
  const stops = [talk.messages.subscribe(draw), talk.status.subscribe(draw)];
  draw();
  let isSending = false;

  return {
    async send() {
      // The words stay in the box until they are on screen.
      if (isSending) return;
      isSending = true;
      const { text, files } = screen;
      const taken = await talk.ask({ text, files }).finally(() => void (isSending = false));
      // What was added while this was on its way is still to be sent.
      if (taken.text && screen.text.startsWith(text)) {
        screen.text = screen.text.slice(text.length).trimStart();
      }
      if (taken.files) screen.files = screen.files.filter((file) => !files.includes(file));
    },
    leave: () => stops.forEach((stop) => stop()),
  };
}

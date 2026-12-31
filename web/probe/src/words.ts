// MIT-licensed project file (not derived from DeepTutor sources).
import type { ComposerItem } from "../../core/composer/composer";
import type { Book, Kept, Shelf } from "../../core/library/library";
import type { PageContent, ReadingState } from "../../core/reading/open-book";
import type { Status } from "../../core/turn/conversation-status";
import type { Message } from "../../core/turn/messages";
import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";

export const problems: Record<TurnProblem["code"], string> = {
  connectionLost: "连接断了，这次回答没有写完。", unreachable: "连不上服务器。",
  filesNotUploaded: "附件没有传上去，这条没有发出。", filesRefused: "服务器没有收下附件，这条没有发出。",
  unsentNotSaved: "浏览器没能存下这条的副本。", unsentNotMoved: "没发出去的话留在了“新对话”里。",
  submissionRecoveryPending: "上一次发送还在核对，副本已保留，请稍等后重试。",
  submissionRecoveryReview: "无法自动重试。请先复制保存，核对对话中是否已有记录，再请维护者协助确认后重发。",
  otherVersionNotStopped: "另一版停不下来，这条没有发出。", editNotSent: "改过的问题没有发出，回到那个对话还在。",
  deleteFailed: "没有删掉。", replyUnconfirmed: "不知道回答有没有送到，可以再发一次。",
  alreadyAnswered: "这个问题已经有别的回答了，这句没有发出。", learningModeNotChanged: "没有切换成功。",
  refused: "服务器没有接受：",
};
export const notices: Partial<Record<TurnNotice["code"], string>> = {
  pageOutdated: "页面太旧了，请刷新。", sentAsMessage: "导师的问题已经结束，这句当新消息发出了。",
};
type Failure = Extract<ComposerItem["state"], { is: "failed" }>["code"];
export const failures: Record<Failure, string> = {
  unsupported: "不支持这种文件", empty: "是空文件", too_large: "太大了", message_too_large: "加上它，这条消息就太大了",
  too_many_photos: "照片太多了", unreadable_photo: "照片打不开", quota: "空间满了", storage: "服务器没能存下",
  interrupted: "没传完", signed_out: "登录过期，没传完", expired: "放太久，已过期，要重新加", missing: "服务器没收下，要重新加",
};
export const phases: Record<Status["phase"], string> = {
  loading: "正在打开…", unavailable: "打不开。", accountChanged: "已换成另一个账号。", idle: "",
  sending: "正在发送…", answering: "正在回答…", waitingForStudent: "导师在等你回答。",
};
export const states: Partial<Record<Message["state"], string>> = {
  sending: "发送中", unsent: "没有发出去", stopped: "已停止", failed: "没有写完",
};
type Why = Extract<ReadingState, { is: "unavailable" }>["why"];
export const closedBook: Record<Why, string> = {
  deleted: "已经删除了。", deletedOrNotAllowed: "已经删除，或者你没有权限看。", unreadable: "这个文件打不开。",
  tooLarge: "文件太大，不能在这里看。", offline: "连不上服务器。", failed: "服务器出错了。",
  accountChanged: "已换成另一个账号。",
};
export const pageTexts: Record<Extract<PageContent["text"], string>, string> = {
  loading: "正在取文字…", recognizing: "这一页还在识别，先看图片。", none: "这一页没有文字，只有图片。",
  failed: "没有取到文字。",
};
export const bookStates: Record<Book["reading"], string> = {
  ready: "", recognizing: "（正在识别）", failed: "（没有识别出来）",
};
export const notLoaded: Record<NonNullable<Shelf["problem"]>, string> = {
  offline: "连不上服务器。", failed: "没有取到。",
};
export const notKept: Record<Extract<Kept, { problem: string }>["problem"], string> = {
  gone: "这个文件已经不在了。", notAllowed: "这个文件不能存进书架。",
  offline: "连接断了，不确定有没有存上。可以再试一次，不会存两份。", failed: "没有存进去。",
};

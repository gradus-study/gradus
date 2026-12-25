// MIT-licensed project file (not derived from DeepTutor sources).
import type { Status } from "../../core/turn/conversation-status";
import type { Message } from "../../core/turn/messages";
import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";

export const problems: Record<TurnProblem["code"], string> = {
  connectionLost: "连接断了，这次回答没有写完。", unreachable: "连不上服务器。",
  filesNotUploaded: "附件没有传上去，这条没有发出。", filesRefused: "服务器没有收下附件，这条没有发出。",
  unsentNotSaved: "浏览器没能存下这条的副本。", unsentNotMoved: "没发出去的话留在了“新对话”里。",
  otherVersionNotStopped: "另一版停不下来，这条没有发出。", editNotSent: "改过的问题没有发出，回到那个对话还在。",
  deleteFailed: "没有删掉。", replyUnconfirmed: "不知道回答有没有送到，可以再发一次。",
  alreadyAnswered: "这个问题已经有别的回答了，这句没有发出。", learningModeNotChanged: "没有切换成功。",
  refused: "服务器没有接受：",
};
export const notices: Partial<Record<TurnNotice["code"], string>> = {
  pageOutdated: "页面太旧了，请刷新。", sentAsMessage: "导师的问题已经结束，这句当新消息发出了。",
};
export const phases: Record<Status["phase"], string> = {
  loading: "正在打开…", unavailable: "打不开。", accountChanged: "已换成另一个账号。", idle: "",
  sending: "正在发送…", answering: "正在回答…", waitingForStudent: "导师在等你回答。",
};
export const states: Partial<Record<Message["state"], string>> = {
  sending: "发送中", unsent: "没有发出去", stopped: "已停止", failed: "没有写完",
};

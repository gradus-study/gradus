// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/transport/socket.ts.
export interface SocketMessageEvent {
  data: unknown;
  /** Of a close: the code the server or the browser gave. */
  code?: number;
}

export interface TurnSocket {
  readonly readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  addEventListener(
    type: "open" | "message" | "close" | "error",
    listener: (event: SocketMessageEvent) => void,
  ): void;
}

export type TurnSocketFactory = (url: string) => TurnSocket;

/** The close code with which the server says that it could not decide yet whether to let the
 *  page in. It has handled nothing that was sent. */
export const TRY_AGAIN_LATER = 1013;

export const SOCKET_CONNECTING = 0;
export const SOCKET_OPEN = 1;

export function browserSocketFactory(url: string): TurnSocket {
  return new WebSocket(url) as unknown as TurnSocket;
}

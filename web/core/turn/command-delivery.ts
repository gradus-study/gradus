// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/transport/command-delivery.ts.
/** No confirmation came for a command. The server may still have taken it, so this is not a rejection. */
export class CommandDeliveryError extends Error {
  constructor() {
    super("command_delivery_unconfirmed");
    this.name = "CommandDeliveryError";
  }
}

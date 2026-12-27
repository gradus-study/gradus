"use client";
// Modified by the Gradus project, 2026.
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  InlineTextConfirmField,
  useNumberValidator,
} from "./InlineSettingField";
import { SettingRow, SettingSection, inputClass } from "./shared";
import { apiFetch, apiUrl } from "@/core/http/client";
import {
  DEFAULT_CHAT_RESPONSE_TIMEOUT_SECONDS,
  MAX_CHAT_RESPONSE_TIMEOUT_SECONDS,
  MIN_CHAT_RESPONSE_TIMEOUT_SECONDS,
  clampChatResponseTimeout,
  writeStoredChatResponseTimeout,
} from "@/context/app-shell-storage";

/**
 * Per-user chat idle-timeout control. Self-contained (its own fetch + save via
 * the dedicated `/settings/chat-response-timeout` endpoint) and renders
 * independently of the admin network settings below, so any user can adjust it.
 * Mirrors the value to localStorage so the chat watchdog picks it up at once.
 */
export default function ChatResponseTimeoutSection() {
  const { t } = useTranslation();
  const [seconds, setSeconds] = useState<number>(
    DEFAULT_CHAT_RESPONSE_TIMEOUT_SECONDS,
  );
  const [loadError, setLoadError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const validateTimeout = useNumberValidator({
    min: MIN_CHAT_RESPONSE_TIMEOUT_SECONDS,
    max: MAX_CHAT_RESPONSE_TIMEOUT_SECONDS,
    integer: true,
  });

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const response = await apiFetch(apiUrl("/api/settings"));
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = (await response.json().catch(() => ({}))) as {
          ui?: { chat_response_timeout?: number };
        };
        const value = clampChatResponseTimeout(
          Number(data?.ui?.chat_response_timeout) ||
            DEFAULT_CHAT_RESPONSE_TIMEOUT_SECONDS,
        );
        if (cancelled) return;
        setSeconds(value);
        setLoaded(true);
        writeStoredChatResponseTimeout(value);
      } catch (err) {
        if (!cancelled)
          setLoadError(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const commitTimeout = async (rawValue: string) => {
    const value = clampChatResponseTimeout(Number(rawValue.trim()));
    const response = await apiFetch(
      apiUrl("/api/settings/chat-response-timeout"),
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_response_timeout: value }),
      },
    );
    if (!response.ok) throw new Error(t("Failed to save."));
    setSeconds(value);
    writeStoredChatResponseTimeout(value);
  };

  return (
    <SettingSection
      title={t("Chat response timeout")}
      description={t(
        "How long chat waits for a reply before showing a timeout error.",
      )}
    >
      <SettingRow
        title={t("Timeout (seconds)")}
        description={t(
          "Between {{min}} and {{max}} seconds. Takes effect immediately — no restart.",
          {
            min: MIN_CHAT_RESPONSE_TIMEOUT_SECONDS,
            max: MAX_CHAT_RESPONSE_TIMEOUT_SECONDS,
          },
        )}
        control={
          <InlineTextConfirmField
            type="number"
            commitMode="blur"
            ariaLabel={t("Timeout (seconds)")}
            disabled={!loaded}
            min={MIN_CHAT_RESPONSE_TIMEOUT_SECONDS}
            max={MAX_CHAT_RESPONSE_TIMEOUT_SECONDS}
            value={String(seconds)}
            validate={validateTimeout}
            className={`${inputClass} w-28`}
            onCommit={commitTimeout}
          />
        }
      />
      {loadError && (
        <p className="px-1 pb-3 text-[11.5px] text-[var(--muted-foreground)]">
          {loadError}
        </p>
      )}
    </SettingSection>
  );
}

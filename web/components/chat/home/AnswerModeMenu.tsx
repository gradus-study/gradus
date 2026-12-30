"use client";
// Modified by the Gradus project, 2026.
// Personas are named and searched by their display name, never by the stored
// id, and the standard option means "my default persona".

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { ArrowUpRight, UserRound } from "lucide-react";
import { useTranslation } from "react-i18next";
import { listPersonas, type PersonaInfo } from "@/lib/personas-api";
import { personaDescription, personaLabel } from "@/lib/persona-display";
import type { ResourceKind } from "@/lib/resource-reuse";
import {
  TrayFoot,
  TrayList,
  TrayMenu,
  TrayOption,
  TrayReuse,
  TraySearch,
  TraySection,
  type TrayPlacement,
} from "./ComposerTrayMenu";
import { PlainVoiceIcon } from "./ComposerIcons";

const SEARCH_FROM = 9;

export interface AnswerModeProps {
  /** DeepTutor's own register for this conversation; "" is its usual voice. */
  persona?: { value: string; onChange: (persona: string) => void };
  /** Controlled open state, so `/persona` can open this list. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

/** In what voice this conversation is answered — the right end of the composer tray. */
export default function AnswerModeMenu({
  persona,
  open,
  onOpenChange,
  placement,
}: AnswerModeProps & { placement: TrayPlacement }) {
  const { t } = useTranslation();
  // Loaded here, not in the list, so the closed trigger can name the voice
  // instead of printing its id. Client-cached by the personas API.
  const [personas, setPersonas] = useState<PersonaInfo[] | null>(null);
  const wantsPersonas = Boolean(persona);
  useEffect(() => {
    if (!wantsPersonas) return;
    let alive = true;
    void listPersonas()
      .then((items) => {
        if (alive) setPersonas(items);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [wantsPersonas]);
  // The trigger names the voice.
  const icon: ReactNode = <UserRound size={14} strokeWidth={1.7} className="shrink-0" />;
  let value = t("Default");
  if (persona?.value) {
    const voice = personas?.find((item) => item.name === persona.value);
    value = voice ? personaLabel(t, voice) : "…";
  }
  return (
    <TrayMenu
      icon={icon}
      label={t("Preferences")}
      value={value}
      active={Boolean(persona?.value)}
      placement={placement}
      align="end"
      open={onOpenChange ? open : undefined}
      onOpenChange={onOpenChange}
    >
      {(close) => (
        <AnswerList
          persona={persona}
          personas={personas ?? []}
          close={close}
        />
      )}
    </TrayMenu>
  );
}

function AnswerList({
  persona,
  personas,
  close,
}: Pick<AnswerModeProps, "persona"> & {
  personas: PersonaInfo[];
  close: () => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");

  const needle = query.trim().toLocaleLowerCase();
  const matches = (...text: (string | undefined)[]) =>
    !needle || text.join(" ").toLocaleLowerCase().includes(needle);
  const styleRows = personas.filter((item) =>
    matches(personaLabel(t, item), personaDescription(t, item)),
  );
  const total = personas.length;
  const reuse: ResourceKind[] = persona ? ["persona"] : [];

  return (
    <>
      {total >= SEARCH_FROM && (
        <TraySearch value={query} onChange={setQuery} placeholder={t("composer.tray.searchAnswer")} />
      )}
      <TrayList label={t("Preferences")}>
        {persona && (
          <TraySection title={t("Response style")}>
            {matches(t("Default")) && (
              <TrayOption
                selected={!persona.value}
                onSelect={() => {
                  persona.onChange("");
                  close();
                }}
                leading={<PlainVoiceIcon size={16} strokeWidth={1.6} />}
                title={t("Default")}
                meta={t("shell.persona.defaultDescription")}
              />
            )}
            {styleRows.map((item) => (
              <TrayOption
                key={item.name}
                selected={persona.value === item.name}
                onSelect={() => {
                  persona.onChange(item.name);
                  close();
                }}
                leading={<UserRound size={14} strokeWidth={1.7} />}
                title={personaLabel(t, item)}
                meta={personaDescription(t, item)}
              />
            ))}
          </TraySection>
        )}
        {needle && !styleRows.length && (
          <p className="dt-tray-empty">{t("navigation.noResults")}</p>
        )}
      </TrayList>
      <TrayFoot>
        {reuse.length > 0 && <TrayReuse kinds={reuse} />}
        <Link href="/personalization" prefetch={false} onClick={close}>
          {t("navigation.personalization")}
          <ArrowUpRight size={13} strokeWidth={1.9} />
        </Link>
      </TrayFoot>
    </>
  );
}

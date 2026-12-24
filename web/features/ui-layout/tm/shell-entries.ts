// MIT-licensed project file (not derived from DeepTutor sources).
import {
  CalendarDays,
  Columns3,
  Database,
  GraduationCap,
  PenLine,
  UserRound,
  type LucideIcon,
} from "lucide-react";
import { LEARNING_HUB } from "@/lib/learning-routes";

/**
 * The places the shell links to.
 *
 * Partners, voice, the workspace switcher and the /space hub are
 * not linked; their routes stay.
 */
export interface ShellEntry {
  href: string;
  /** i18n key. */
  label: string;
  icon: LucideIcon;
}

/** The sidebar's main places, under new chat and search. */
export const MAIN_ENTRIES: readonly ShellEntry[] = [
  { href: LEARNING_HUB, label: "shell.myLearning", icon: GraduationCap },
  { href: "/knowledge-bases", label: "shell.knowledgeBases", icon: Database },
  { href: "/space/personas", label: "shell.personas", icon: UserRound },
];

/** Tools kept from the upstream app, in the account menu's "More". */
export const MORE_ENTRIES: readonly ShellEntry[] = [
  { href: "/calendar", label: "shell.calendar", icon: CalendarDays },
  { href: "/kanban", label: "shell.taskBoard", icon: Columns3 },
  { href: "/co-writer", label: "shell.notebook", icon: PenLine },
];

/**
 * An entry is current on its own pages. A learning conversation lives on
 * /chat like any conversation, so "My learning" is current only on the
 * learning pages themselves; the sidebar marks the conversation's row.
 */
export function isEntryActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

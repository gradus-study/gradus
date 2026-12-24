// MIT-licensed project file (not derived from DeepTutor sources).

import {
  Activity,
  Archive,
  AudioLines,
  BarChart3,
  Bot,
  Brain,
  Clapperboard,
  Database,
  FileScan,
  FolderOpen,
  Image as ImageIcon,
  KeyRound,
  Library,
  ListChecks,
  Network,
  Paperclip,
  Search,
  SlidersHorizontal,
  Users,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import type { Lang } from "@/features/settings/navigation/settings-nav";
import { resolveSettingsKey } from "@/features/settings/navigation/settings-nav";

/**
 * The admin panel information architecture. Admin
 * configuration left the user settings rail for this separate `/admin`
 * panel, grouped the way the upstream settings groups were, with the user
 * and content pages first. Every entry reuses an existing page component.
 */
export interface AdminPageEntry {
  key: string;
  label: Lang;
  icon: LucideIcon;
}

export interface AdminPageGroup {
  label: Lang;
  entries: AdminPageEntry[];
}

export const ADMIN_PAGE_GROUPS: AdminPageGroup[] = [
  {
    label: { en: "Users & content", zh: "用户与内容" },
    entries: [
      { key: "users", label: { en: "Settings tab users", zh: "用户" }, icon: Users },
      { key: "question-sources", label: { en: "Question sources", zh: "题库来源" }, icon: Library },
    ],
  },
  {
    label: { en: "Models & services", zh: "模型与服务" },
    entries: [
      { key: "connections", label: { en: "Providers", zh: "提供方" }, icon: KeyRound },
      { key: "llm", label: { en: "Settings tab models", zh: "模型" }, icon: Brain },
      { key: "task-models", label: { en: "Task models", zh: "后台任务模型" }, icon: ListChecks },
      { key: "embedding", label: { en: "Embedding models", zh: "嵌入模型" }, icon: Database },
      { key: "search", label: { en: "Search", zh: "搜索" }, icon: Search },
      { key: "voice", label: { en: "Voice", zh: "语音" }, icon: AudioLines },
      { key: "document-parsing", label: { en: "Document Parsing", zh: "文档解析" }, icon: FileScan },
    ],
  },
  {
    label: { en: "Learning & conversation", zh: "学习与对话" },
    entries: [
      { key: "attachments", label: { en: "Attachments", zh: "附件" }, icon: Paperclip },
    ],
  },
  {
    label: { en: "Features & integrations", zh: "功能与集成" },
    entries: [
      { key: "tools", label: { en: "Tools", zh: "工具" }, icon: Wrench },
      { key: "capabilities", label: { en: "Capabilities", zh: "能力" }, icon: SlidersHorizontal },
      // The family row stands for every connected-agent editor (sub-nav inside).
      { key: "agent-claude-code", label: { en: "Connected agents", zh: "连接的智能体" }, icon: Bot },
    ],
  },
  {
    label: { en: "System", zh: "系统" },
    entries: [
      { key: "workspace", label: { en: "navigation.workspace", zh: "工作区" }, icon: FolderOpen },
      { key: "data-migration", label: { en: "Data migration", zh: "数据迁移" }, icon: Archive },
      { key: "usage", label: { en: "Usage statistics", zh: "用量统计" }, icon: BarChart3 },
      { key: "network", label: { en: "Network", zh: "网络" }, icon: Network },
      { key: "status", label: { en: "Runtime status", zh: "运行状态" }, icon: Activity },
    ],
  },
];

export const ADMIN_PANEL_ID = "admin-tabpanel";
export const adminTabId = (key: string) => `admin-tab-${key}`;
export const adminPanelHref = (key: string) => `/admin/${key}`;

/**
 * Pages that save each change where it happens. The page-wide draft
 * bar belongs to the staged editors; showing it over a board that has already
 * written every edit would claim there is something left to apply.
 */
export const PER_EDIT_ADMIN_KEYS: ReadonlySet<string> = new Set([
  "connections",
  "llm",
  "task-models",
  "embedding",
  "voice",
  "tts",
  "stt",
]);

/** The panel lands on the user-management page. */
export const ADMIN_DEFAULT_KEY = "users";

const ADMIN_PAGE_KEYS = new Set(
  ADMIN_PAGE_GROUPS.flatMap((group) => group.entries.map((entry) => entry.key)),
);

export interface AdminRoute {
  key: string;
  unknown?: boolean;
}

/**
 * Resolve an `/admin/<section>` path to a panel page. Aliases fold the way
 * the settings navigation does (tts/stt → voice, models → llm, …); the
 * document-parsing engine page keeps its own key instead of folding into
 * the Library alias.
 */
export function resolveAdminRoute(section: string): AdminRoute {
  const rawKey = (section || "").trim();
  if (!rawKey) return { key: ADMIN_DEFAULT_KEY };
  if (rawKey === "document-parsing" || rawKey === "knowledge") {
    return { key: "document-parsing" };
  }
  const key = resolveSettingsKey(rawKey);
  if (ADMIN_PAGE_KEYS.has(key) || key.startsWith("agent-")) return { key };
  return { key: ADMIN_DEFAULT_KEY, unknown: true };
}

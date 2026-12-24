// Modified by the Gradus project, 2026.
import type { AppLanguage } from "@/i18n/languages";

export type ToolAvailabilityLanguage = AppLanguage;

export type ToolAvailabilityCopy = {
  badge: string;
  detail: string;
  href?: string;
};

export function toolEffectiveEnabled(
  savedEnabled: boolean,
  available: boolean,
  comingSoon: boolean,
): boolean {
  return savedEnabled && available && !comingSoon;
}

export function toolAvailabilityCopy(
  reason: string | null | undefined,
  language: ToolAvailabilityLanguage,
): ToolAvailabilityCopy {
  if (reason === "search_provider_not_configured") {
    return language === "zh"
      ? {
          badge: "未配置",
          detail: "请先在搜索设置中配置搜索提供商。",
          href: "/settings#search",
        }
      : {
          badge: "Not configured",
          detail:
            "Configure a search provider in Search settings first.",
          href: "/settings#search",
        };
  }
  if (reason === "search_credentials_missing") {
    return language === "zh"
      ? {
          badge: "缺少凭证",
          detail: "当前搜索提供商缺少所需凭证，请检查搜索设置。",
          href: "/settings#search",
        }
      : {
          badge: "Credentials missing",
          detail:
            "The selected search provider needs credentials. Check Search settings.",
          href: "/settings#search",
        };
  }
  return language === "zh"
    ? { badge: "暂不可用", detail: "该工具的运行服务当前不可用。" }
    : {
        badge: "Unavailable",
        detail: "This tool's runtime service is unavailable.",
      };
}

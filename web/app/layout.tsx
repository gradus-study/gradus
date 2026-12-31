// Modified by the Gradus project, 2026.
// The document title is the product name, Gradus, and the icon is the Gradus saucer;
// the Gradus layout's styles load with the others.
// The app-wide keyboard-shortcut help dialog mounts here once.
import type { Metadata, Viewport } from "next";
import "@fontsource-variable/inter";
import "./themes/fonts/noto-sans-sc.css";
import "./globals.css";
import "./themes/tokens.css";
import "@/features/ui-layout/classic/classic.css";
import "@/features/ui-layout/modern/modern.css";
import "@/features/ui-layout/tm/tm.css";
import ThemeScript from "@/components/ThemeScript";
import ToastViewport from "@/components/common/ToastViewport";
import ShortcutHelpDialog from "@/components/common/ShortcutHelpDialog";
import MotionProvider from "@/components/common/MotionProvider";
import SettingsReturnTracker from "@/components/settings/SettingsReturnTracker";
import { LegacyScopeCanonicalizer } from "@/components/layout/LegacyScopeCanonicalizer";
import { AppShellProvider } from "@/context/AppShellContext";
import { I18nClientBridge } from "@/i18n/I18nClientBridge";

export const viewport: Viewport = { interactiveWidget: "resizes-content" };

export const metadata: Metadata = {
  title: "Gradus",
  icons: {
    icon: [
      { url: "/brand/icon.svg", type: "image/svg+xml" },
      { url: "/brand/icon-32.png", type: "image/png", sizes: "32x32" },
    ],
    apple: "/brand/apple-touch-icon.png",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      data-scroll-behavior="smooth"
    >
      <head>
        <ThemeScript />
      </head>
      <body
        className="font-sans bg-[var(--background)] text-[var(--foreground)]"
        suppressHydrationWarning
      >
        <AppShellProvider>
          <SettingsReturnTracker />
          <LegacyScopeCanonicalizer />
          <MotionProvider>
            <I18nClientBridge>{children}</I18nClientBridge>
          </MotionProvider>
          <ToastViewport />
          <ShortcutHelpDialog />
        </AppShellProvider>
      </body>
    </html>
  );
}

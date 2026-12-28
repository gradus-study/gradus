// Modified by the Gradus project, 2026.
import { SIGNED_OUT_PATH_PREFIX } from "@/lib/theme";
import {
  DEFAULT_UI_LAYOUT,
  UI_LAYOUTS,
  UI_LAYOUT_ATTRIBUTE,
  UI_LAYOUT_STORAGE_KEY,
} from "@/lib/ui-layout";
import {
  CLARITY_APPEARANCE_STORAGE_KEY,
  RADIX_APPEARANCE_STORAGE_KEY,
  DEFAULT_SKIN,
  SKINS,
  SKIN_ATTRIBUTE,
  SKIN_STORAGE_KEY,
} from "@/lib/theme-skins";

/**
 * ThemeScript - Initializes theme from localStorage before React hydration
 * This prevents the flash of wrong theme on page load.
 *
 * Must be a Server Component: in Next.js / React 19, <script> tags rendered
 * by Client Components are inert on the client. Rendering it from the server
 * inlines the snippet into the SSR HTML so the browser executes it before
 * hydration.
 */
export default function ThemeScript() {
  const themeScript = `
    (function() {
      var html = document.documentElement;
      function isSignedOutPage() {
        var path = window.location.pathname;
        return path === '${SIGNED_OUT_PATH_PREFIX}' || path.indexOf('${SIGNED_OUT_PATH_PREFIX}/') === 0;
      }
      var signedOutPage = isSignedOutPage();
      // Skin axis first (see lib/theme-skins.ts): it decides how the palette
      // below maps onto classes. A missing or unknown value gets the default.
      var skin = '${DEFAULT_SKIN}';
      try {
        var storedSkin = localStorage.getItem('${SKIN_STORAGE_KEY}');
        if (!signedOutPage && ${JSON.stringify(SKINS)}.indexOf(storedSkin) >= 0) skin = storedSkin;
      } catch (e) {
        /* localStorage may be disabled */
      }
      html.setAttribute('${SKIN_ATTRIBUTE}', skin);
      // Palette (lib/theme.ts effectivePreference + paletteClasses): Clarity / Radix
      // reads its own light/dark key, the upstream skin its browser-local one.
      // Missing, "system" or unrecognized: paint the OS appearance for this
      // load only, never freezing it into localStorage.
      var theme;
      try {
        if (signedOutPage) {
          theme = null;
        } else if (skin !== 'deeptutor') {
          var mode = localStorage.getItem(skin === 'radix' ? '${RADIX_APPEARANCE_STORAGE_KEY}' : '${CLARITY_APPEARANCE_STORAGE_KEY}');
          theme = mode === 'light' ? 'snow' : mode === 'dark' ? 'dark' : null;
        } else {
          theme = localStorage.getItem('deeptutor-theme');
        }
      } catch (e) {
        theme = null;
      }
      if (theme !== 'light' && theme !== 'dark' && theme !== 'glass' && theme !== 'snow') {
        try {
          theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'snow';
        } catch (e) {
          theme = 'snow';
        }
      }
      html.classList.remove('dark', 'theme-glass', 'theme-snow');
      if (skin !== 'deeptutor') {
        if (theme === 'dark' || theme === 'glass') html.classList.add('dark');
      } else if (theme === 'dark') {
        html.classList.add('dark');
      } else if (theme === 'glass') {
        html.classList.add('dark', 'theme-glass');
      } else if (theme === 'snow') {
        html.classList.add('theme-snow');
      }
      if (signedOutPage) {
        try {
          var systemMedia = window.matchMedia('(prefers-color-scheme: dark)');
          systemMedia.addEventListener('change', function(event) {
            if (!isSignedOutPage()) return;
            html.classList.remove('dark', 'theme-glass', 'theme-snow');
            if (event.matches) html.classList.add('dark');
          });
        } catch (e) {
          /* matchMedia may be unavailable */
        }
      }
      // UI layout tokens (see lib/ui-layout.ts) must also paint before React.
      try {
        const layout = localStorage.getItem('${UI_LAYOUT_STORAGE_KEY}');
        document.documentElement.setAttribute(
          '${UI_LAYOUT_ATTRIBUTE}',
          ${JSON.stringify(UI_LAYOUTS)}.indexOf(layout) >= 0 ? layout : '${DEFAULT_UI_LAYOUT}',
        );
      } catch (e) {
        document.documentElement.setAttribute('${UI_LAYOUT_ATTRIBUTE}', '${DEFAULT_UI_LAYOUT}');
      }
    })();
  `;

  return (
    <script
      dangerouslySetInnerHTML={{ __html: themeScript }}
      suppressHydrationWarning
    />
  );
}

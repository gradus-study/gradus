// Modified by the Gradus project, 2026.
module.exports = {
  forbidden: [
    {
      name: "no-circular",
      severity: "error",
      from: {},
      to: { circular: true },
    },
    {
      name: "contracts-are-leaves",
      severity: "error",
      from: { path: "^contracts/" },
      to: { path: "^(?!contracts/|node_modules/)" },
    },
    {
      name: "core-is-plain-typescript",
      comment:
        "core/ serves every interface, so it may use only itself, contracts/ and the packages listed here. " +
        "Pass anything from a framework, the browser page or another directory in as an argument.",
      severity: "error",
      from: { path: "^core/" },
      // An entry that the resolver does not find, such as katex/contrib/mhchem, keeps its bare name.
      to: { path: "^(?!(core|contracts)/|(node_modules/)?(unified|remark-[^/]+|katex)/)" },
    },
    {
      name: "page-view-knows-no-interface",
      comment:
        "page-view/ draws pages for every interface, so it may use only itself, core/ and pdf.js. " +
        "What it should say or fetch is passed in.",
      severity: "error",
      from: { path: "^page-view/" },
      to: { path: "^(?!(page-view|core)/|(node_modules/)?pdfjs-dist/)" },
    },
    {
      name: "shared-does-not-depend-up",
      severity: "error",
      from: { path: "^shared/" },
      to: { path: "^(app|components|context|features)/" },
    },
    {
      name: "feature-domain-does-not-render",
      severity: "error",
      from: {
        path: "^features/[^/]+/(model|store|transport)/",
        pathNot: "^features/settings/store/SettingsStore\\.tsx$",
      },
      to: { path: "^(app|components|context)/" },
    },
    {
      name: "lib-does-not-depend-on-ui",
      severity: "error",
      from: { path: "^lib/" },
      to: { path: "^(app|components|context)/" },
    },
    {
      name: "no-route-page-imports",
      severity: "error",
      from: {},
      to: { path: "/page\\.(?:ts|tsx)$" },
    },
  ],
  options: {
    doNotFollow: { path: "node_modules" },
    // Leave node_modules out of this: what is excluded here is invisible to the rules, and one that
    // forbids a package would then always pass. doNotFollow already keeps the run from entering it.
    exclude: "(^|/)\\.next/",
    tsConfig: { fileName: "tsconfig.json" },
    tsPreCompilationDeps: true,
    enhancedResolveOptions: {
      extensions: [".ts", ".tsx", ".js", ".jsx", ".json"],
    },
    reporterOptions: {
      dot: { collapsePattern: "node_modules/[^/]+" },
    },
  },
};

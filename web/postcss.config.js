// Modified by the Gradus project, 2026.
const path = require("node:path");

module.exports = {
  plugins: {
    "@tailwindcss/postcss": {},
    // `next dev` requires plugins from its own build folder, so a relative path is not found.
    [path.join(__dirname, "postcss.tailwind-compat.cjs")]: {},
    // Tailwind prefixes only the files it compiles; module CSS and the page
    // stylesheets still need prefixes, e.g. -webkit-mask-image before Chrome 120.
    // Tailwind's own prefixes stay: Safari before 18 needs -webkit-backdrop-filter.
    autoprefixer: { remove: false },
  },
};

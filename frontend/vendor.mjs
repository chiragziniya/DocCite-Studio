// Copies pinned third-party files next to the other static files, so the application never
// loads anything from a CDN. Every file is accompanied by its licence.
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

const out = new URL("../app/static/vendor/", import.meta.url);
const modules = new URL("./node_modules/", import.meta.url);
const copy = (from, to) => copyFileSync(new URL(from, modules), new URL(to, out));
mkdirSync(out, { recursive: true });

copy("htmx.org/dist/htmx.min.js", "htmx.min.js");
copy("htmx.org/LICENSE", "htmx.LICENSE.txt");
copy("@fontsource-variable/inter/files/inter-latin-wght-normal.woff2", "inter-latin.woff2");
copy("@fontsource-variable/inter/files/inter-latin-ext-wght-normal.woff2", "inter-latin-ext.woff2");
copy("@fontsource-variable/inter/LICENSE", "inter.LICENSE.txt");
copy("lucide-static/LICENSE", "lucide.LICENSE.txt");

// Only the icons in use. Templates refer to them with the `icon` macro.
const icons = [
  "arrow-right", "arrow-up", "book-open", "bot", "check", "chevron-right", "chevrons-up-down",
  "circle-alert", "circle-check", "copy", "database", "download", "ellipsis", "file", "file-code",
  "file-spreadsheet", "file-text", "file-type", "key-round", "layers", "layout-dashboard",
  "library", "loader-circle", "log-out", "menu", "message-square", "message-square-plus", "moon",
  "image", "notebook-pen", "palette", "pencil", "plus", "refresh-cw", "search", "settings",
  "shield-check", "sparkles", "square", "sun", "trash-2", "triangle-alert", "upload", "x",
];
const symbols = icons.map((name) => {
  const svg = readFileSync(new URL(`lucide-static/icons/${name}.svg`, modules), "utf8");
  const body = svg.replace(/<!--[\s\S]*?-->/g, "").replace(/^[\s\S]*?<svg[^>]*>|<\/svg>\s*$/g, "");
  return `<symbol id="${name}" viewBox="0 0 24 24">${body.replace(/\s*\n\s*/g, "")}</symbol>`;
});
writeFileSync(
  new URL("icons.svg", out),
  `<svg xmlns="http://www.w3.org/2000/svg">\n${symbols.join("\n")}\n</svg>\n`,
);

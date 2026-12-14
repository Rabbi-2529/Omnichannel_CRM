// Copies the front-end libraries from node_modules into static/vendor.
// Usage: npm install && npm run vendor
import { cpSync, mkdirSync, readFileSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const nm = join(root, "node_modules");
const out = join(root, "static", "vendor");

const files = [
  ["@tabler/core/dist/css/tabler.min.css", "tabler/tabler.min.css"],
  // optional theme presets: accent colors (data-bs-theme-primary) and corner radius
  ["@tabler/core/dist/css/tabler-themes.min.css", "tabler/tabler-themes.min.css"],
  ["@tabler/core/dist/js/tabler.min.js", "tabler/tabler.min.js"],
  ["@tabler/icons-webfont/dist/tabler-icons.min.css", "tabler-icons/tabler-icons.min.css"],
  ["htmx.org/dist/htmx.min.js", "htmx/htmx.min.js"],
  ["alpinejs/dist/cdn.min.js", "alpine/alpine.min.js"],
  // Select2 (every <select> in the panels) needs jQuery; DataTables 3 does not.
  ["jquery/dist/jquery.min.js", "jquery/jquery.min.js"],
  ["select2/dist/js/select2.min.js", "select2/select2.min.js"],
  ["select2/dist/js/i18n/bn.js", "select2/i18n/bn.js"],
  ["select2/dist/css/select2.min.css", "select2/select2.min.css"],
  ["select2-bootstrap-5-theme/dist/select2-bootstrap-5-theme.min.css", "select2/select2-bootstrap-5-theme.min.css"],
  ["datatables.net/js/dataTables.min.js", "datatables/dataTables.min.js"],
  ["datatables.net-bs5/js/dataTables.bootstrap5.min.js", "datatables/dataTables.bootstrap5.min.js"],
  ["datatables.net-bs5/css/dataTables.bootstrap5.min.css", "datatables/dataTables.bootstrap5.min.css"],
  ["datatables.net-responsive/js/dataTables.responsive.min.js", "datatables/dataTables.responsive.min.js"],
  ["datatables.net-responsive-bs5/js/responsive.bootstrap5.min.js", "datatables/responsive.bootstrap5.min.js"],
  ["datatables.net-responsive-bs5/css/responsive.bootstrap5.min.css", "datatables/responsive.bootstrap5.min.css"],
  // Calendar for every date / time field (themed in static/css/app.css)
  ["flatpickr/dist/flatpickr.min.js", "flatpickr/flatpickr.min.js"],
  ["flatpickr/dist/flatpickr.min.css", "flatpickr/flatpickr.min.css"],
  ["flatpickr/dist/l10n/bn.js", "flatpickr/l10n/bn.js"],
];

// The icon CSS loads only some of the font files (about 0.8 MB of 14 MB): copy just those.
const iconCss = readFileSync(join(nm, "@tabler/icons-webfont/dist/tabler-icons.min.css"), "utf8");
const fonts = new Set([...iconCss.matchAll(/url\("\.\/fonts\/([^"?]+)/g)].map((m) => m[1]));
for (const font of fonts) {
  files.push([`@tabler/icons-webfont/dist/fonts/${font}`, `tabler-icons/fonts/${font}`]);
}

rmSync(out, { recursive: true, force: true });
for (const [from, to] of files) {
  const target = join(out, to);
  mkdirSync(dirname(target), { recursive: true });
  cpSync(join(nm, from), target, { recursive: true });
}
console.log(`copied ${files.length} files to static/vendor`);

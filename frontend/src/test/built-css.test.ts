import tailwindcss from "@tailwindcss/vite";
import { build } from "vite";

/** The stylesheet people get: minified, which has dropped rules that worked while developing. */
test("the built stylesheet keeps the frosted glass, in every browser", async () => {
  const made = await build({
    configFile: false,
    logLevel: "silent",
    plugins: [tailwindcss()],
    build: { write: false, rolldownOptions: { input: "src/index.css" } },
  });
  const files = [made].flat().flatMap((m) => ("output" in m ? m.output : []));
  const css = files.map((f) => (f.type === "asset" && f.fileName.endsWith(".css") ? String(f.source) : "")).join("");
  for (const name of ["card", "glass", "material"]) {
    const rule = new RegExp(`\\.${name}\\{[^}]*\\}`).exec(css)?.[0];
    expect(rule, name).toMatch(/[;{]backdrop-filter:/);
    expect(rule, name).toContain("-webkit-backdrop-filter:");
  }
}, 30_000);

import { existsSync, readFileSync, readdirSync } from "node:fs";

import { SITE_URL } from "@/lib/site";
import config from "@/next.config";

const read = (path: string) => readFileSync(path, "utf8");

it("names the same address in every static file", () => {
  expect(read("public/robots.txt")).toContain(`Sitemap: ${SITE_URL}/sitemap.xml`);
  const pages = [...read("public/sitemap.xml").matchAll(/<loc>(.*?)<\/loc>/g)].map(([, url]) => url);
  expect(pages).toEqual([`${SITE_URL}/`, `${SITE_URL}/about-checks`]);
});

it("has every icon that the manifest names", () => {
  for (const { src } of JSON.parse(read("public/site.webmanifest")).icons) {
    expect(existsSync(`public${src}`)).toBe(true);
  }
});

it("ships a licence with every font", () => {
  const files = readdirSync("public/fonts");
  for (const font of files.filter((file) => file.endsWith(".woff2"))) {
    expect(files).toContain(`OFL-${font.replace("-latin.woff2", "")}.txt`);
  }
});

it("uses colours and type sizes only through their names", () => {
  const css = read("styles/globals.css").split("*{box-sizing")[1];
  expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(/i);
  expect(css).not.toMatch(/font-size:\d/);
  expect(css).not.toContain("transition:all");
});

it("breaks long words from a checked site instead of widening the page", () => {
  // `break-word` is not enough: it does not count when a grid measures its columns.
  expect(read("styles/globals.css")).toContain(".result{overflow-wrap:anywhere}");
});

it("does the same for the pages about watches", () => {
  expect(read("styles/globals.css")).toContain(".any{overflow-wrap:anywhere}");
});

it("keeps search engines and other sites away from the addresses of watches", async () => {
  const rules = (await config.headers?.()) ?? [];
  for (const source of ["/watch", "/manage", "/status/:path*"]) {
    const index = rules.findIndex((rule) => rule.source === source);
    // The last rule wins, and the one for all pages has another Referrer-Policy.
    expect(index).toBeGreaterThan(rules.findIndex((rule) => rule.source === "/((?!api/).*)"));
    expect(rules[index].headers).toEqual([
      { key: "Referrer-Policy", value: "no-referrer" },
      { key: "X-Robots-Tag", value: "noindex" },
    ]);
  }
  // A page that is closed to robots in robots.txt cannot tell them to leave it out.
  expect(read("public/robots.txt")).not.toMatch(/manage|status|watch/);
});

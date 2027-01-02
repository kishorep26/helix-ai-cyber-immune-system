// Fails when the home page loads more JavaScript than allowed. Run after `npm run build`.
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

// React and the Next.js client are about 111 KB of this. The code of the page itself is about 11.
const LIMIT_KB = 125;
const html = readFileSync(".next/server/pages/index.html", "utf8");
let total = 0;
for (const [tag, path] of html.matchAll(/<script[^>]*\ssrc="\/_next\/([^"?]+)[^>]*>/g)) {
  // Only browsers from before 2018 load the files marked with noModule.
  if (/nomodule/i.test(tag)) continue;
  const size = gzipSync(readFileSync(`.next/${path}`)).length;
  console.log(`${(size / 1024).toFixed(1).padStart(6)} KB  ${path}`);
  total += size;
}
console.log(`${(total / 1024).toFixed(1).padStart(6)} KB  in all, compressed (limit ${LIMIT_KB})`);
if (total === 0 || total > LIMIT_KB * 1024) process.exit(1);

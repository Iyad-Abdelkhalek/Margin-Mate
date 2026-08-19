/** @type {import('next').NextConfig} */
module.exports = {
  reactStrictMode: true,
  // Verification builds set NEXT_DIST_DIR=.next-build so `next build` never
  // clobbers the dev server's .next (mixed chunks crash dev with
  // "__webpack_require__.n is not a function").
  distDir: process.env.NEXT_DIST_DIR || ".next",
};

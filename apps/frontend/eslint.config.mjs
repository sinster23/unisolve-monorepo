import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { FlatCompat } from "@eslint/eslintrc";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const compat = new FlatCompat({ baseDirectory: __dirname });

export default [
  // Vendored Sakuga VFX scripts (MIT) are served as-is and not linted; next-env.d.ts is generated.
  { ignores: ["public/sakuga-vfx/**", "next-env.d.ts", ".next/**", "out/**"] },
  ...compat.extends("next/core-web-vitals", "next/typescript"),
];

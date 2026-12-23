// The five languages must define the same trigger texts.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const keys = (node: unknown, prefix = ""): string[] =>
  typeof node === "string" ? [prefix] : Object.entries(node as object).flatMap(([k, v]) => keys(v, `${prefix}.${k}`));

const texts = (locale: string) => keys(JSON.parse(readFileSync(new URL(`../../i18n/locales/${locale}.json`, import.meta.url), "utf8")).triggers).sort();

test("every language has every trigger text", () => {
  for (const locale of ["en", "de", "fr", "es"]) assert.deepEqual(texts(locale), texts("it"), locale);
});

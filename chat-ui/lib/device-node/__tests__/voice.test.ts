// Which installed voice speaks when the sound does not come from the server.

import assert from "node:assert/strict";
import { test } from "node:test";

import { pickVoice, voicesFor } from "../voice.ts";

const voice = (voiceURI: string, lang: string, over = {}) => ({ voiceURI, name: voiceURI, lang, ...over });
const installed = [
  voice("com.apple.speech.synthesis.voice.Bells", "it-IT"),
  voice("com.apple.voice.compact.it-IT.Alice", "it-IT", { default: true }),
  voice("com.apple.voice.enhanced.it-IT.Federica", "it-IT"),
  voice("com.apple.voice.premium.it-CH.Luca", "it_CH"),
  voice("com.apple.voice.compact.en-US.Samantha", "en-US"),
];

// The default voice of a phone is often its poorest one.
test("the best voice of the language wins over the default one", () => {
  assert.deepEqual(
    voicesFor(installed, "it").map((v) => v.voiceURI.split(".").at(-1)),
    ["Luca", "Federica", "Alice", "Bells"],
  );
  assert.equal(pickVoice(installed, "en")!.lang, "en-US");
  assert.equal(pickVoice(installed, "de"), undefined);
});

test("the person's choice is kept for its language only", () => {
  const alice = installed[1].voiceURI;
  assert.equal(pickVoice(installed, "it-IT", alice)!.voiceURI, alice);
  assert.equal(pickVoice(installed, "en", alice)!.lang, "en-US");
});

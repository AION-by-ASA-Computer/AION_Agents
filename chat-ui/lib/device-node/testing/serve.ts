/**
 * `pnpm mock:devices` — runs the mock gateway on port 8001 and reads commands
 * from stdin, to try the /devices/pair and /device pages without the backend.
 */

import { createInterface } from "node:readline";

import { MockGateway } from "./mock-gateway.ts";

const gateway = new MockGateway();
const apiBase = await gateway.listen(Number(process.env.PORT) || 8001, process.env.PUBLIC_API_URL);
const chatUrl = process.env.CHAT_URL || "http://localhost:8003";

console.log(`mock gateway on ${apiBase}`);
console.log(`pair:  ${chatUrl}/devices/pair#code=${gateway.pairingCode}`);
console.log(`
commands:
  approve | revoke
  stream                         subscribe to vision events of camera-back
  snapshot <target> | record <seconds> | say <text> | show <text>|<option>|<option>
  discover | status <target>`);

const print = (value: unknown) => console.log(JSON.stringify(value));

createInterface({ input: process.stdin }).on("line", (line) => {
  const [command, ...rest] = line.trim().split(" ");
  const argument = rest.join(" ");
  const run = async () => {
    switch (command) {
      case "approve":
        return gateway.approve();
      case "revoke":
        return gateway.revoke();
      case "discover":
        return print(await gateway.request("server/discover"));
      case "status":
        return print(await gateway.call("device.status", { target: argument }));
      case "snapshot":
        return print(await gateway.call("camera.snapshot", { target: argument || "camera-back" }, "granted"));
      case "record":
        return print(await gateway.call("mic.record", { target: "mic", seconds: Number(argument) || 3 }, "granted"));
      case "say":
        return print(await gateway.call("speaker.say", { target: "speaker", text: argument }));
      case "show": {
        const [text, ...options] = argument.split("|");
        return print(await gateway.call("display.show", { target: "display", text, options }));
      }
      case "stream":
        for (const name of ["vision.motion", "vision.person_entered", "vision.person_left"]) {
          void gateway.request("events/stream", {
            name,
            arguments: { target: "camera-back", attach: "snapshot" },
            cursor: null,
          });
        }
        return gateway
          .waitFor((m) => m.method === "notifications/events/event")
          .then(print);
    }
  };
  void run().catch((error: Error) => console.log(error.message));
});

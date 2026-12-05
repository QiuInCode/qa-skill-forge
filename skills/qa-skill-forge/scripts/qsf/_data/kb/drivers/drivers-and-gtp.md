# Driver Cards & GTP Adapter Templates (DESIGN.md §13.1 & §14)

## Web / Playwright (`web-playwright`)
- **Detect**: `playwright` / `playwright-core` dependency or Web app.
- **Priority**: Project Playwright script / `@playwright/cli` first; Playwright MCP optional.
- **Evidence**: a11y tree snapshot, screenshot, console/network errors, trace.
- **Safety**: Only target `localhost` or dedicated test environments; never touch prod URLs.

## Web Canvas (`web-canvas`)
- **Detect**: `pixi.js` / `phaser` / `three` or empty DOM a11y tree.
- **Priority**: `__QSF__` deterministic state hook + Playwright; VLM visual check as weak fallback (`O7`).
- **Evidence**: State dump (`O2`/`O3`) or annotated screenshot (`O7`).

## Node Unit (`node-unit`) & Python (`python`)
- **Detect**: `vitest` / `jest` in `package.json`; `pytest` / `unittest` in `pyproject.toml`.
- **Priority**: Direct CLI (`npm run test`, `pytest -v`, `python3 -m unittest discover -s tests -v`).

## Mobile (`ios-device`, `ios-sim`, `android`)
- **Detect**: `*.xcodeproj`, `Package.swift`, `settings.gradle*`, `capacitor`.
- **Priority**: `swift test`, `xcodebuild test`, `./gradlew test`, `xcrun devicectl device install app` (overlay install only).
- **Safety**: NEVER uninstall apps, NEVER run `simctl erase`, `adb uninstall`, or `pm clear`; NEVER hardcode UDID or `DEVELOPMENT_TEAM`.

## Godot (`godot`)
- **Detect**: `project.godot`.
- **Priority**: `godot --headless --smoke` / `--regress`, GUT / gdUnit4.

## GTP Adapter Templates (`gtp`, JSONL over stdio)
### TypeScript Skeleton (`scripts/gtp-adapter.ts`)
```ts
import * as readline from "node:readline";
const rl = readline.createInterface({ input: process.stdin });
rl.on("line", (line) => {
  const req = JSON.parse(line);
  if (req.op === "hello") {
    console.log(JSON.stringify({ ok: true, gtp: 1, game: "my-game", deterministic: true, caps: ["reset", "actions", "step", "state_key", "save", "load"] }));
  } else if (req.op === "reset") {
    // init(req.seed, req.config)
    console.log(JSON.stringify({ ok: true, obs: {}, state_key: "s0", outcome: "ongoing" }));
  } else if (req.op === "actions") {
    console.log(JSON.stringify({ ok: true, actions: [{ id: "step", cost: 1 }] }));
  } else if (req.op === "step") {
    console.log(JSON.stringify({ ok: true, obs: {}, state_key: "s1", outcome: "win", terminal: true, events: [] }));
  }
});
```

### Swift Skeleton (`Sources/GTPAdapter/main.swift`)
```swift
import Foundation
while let line = readLine() {
    guard let data = line.data(using: .utf8),
          let req = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let op = req["op"] as? String else { continue }
    if op == "hello" {
        print(#"{"ok":true,"gtp":1,"game":"my-game","deterministic":true,"caps":["reset","actions","step","state_key"]}"#)
    }
    fflush(stdout)
}
```

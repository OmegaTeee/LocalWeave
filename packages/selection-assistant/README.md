# selection-daemon

Local replacement for Cherry Studio's Selection Assistant: select text in any
app and a floating toolbar offers actions (translate, explain, summarize,
extract…) backed by the local llama.cpp router (`:9180`). No Electron, no
accounts, nothing leaves the machine except an explicit Search action.

## Install

```zsh
./install.sh
```

Builds `SelectionDaemon.app` into `~/Applications`, seeds
`~/.config/selection-daemon/actions.json` from `actions.default.json`, and
loads the LaunchAgent `com.localweave.selectiondaemon` (login auto-start).

Then grant **Accessibility** to SelectionDaemon.app:
System Settings → Privacy & Security → Accessibility →
SelectionDaemon → on. (The app prompts on first launch.)

## Configuration

`~/.config/selection-daemon/actions.json` (edit, then use the menu-bar
icon → *Reload Actions*):

- `enabled`, `trigger` (`immediate` = toolbar on every selection |
  `command` = hold ⌘ while/after selecting, releases hide it |
  `shortcut` = ⌥⌘S after selecting; ⌥⌘S also works in the other modes),
  `opacity`, `blacklist` (bundle IDs where the toolbar never appears),
  `copy_fallback` (when Accessibility returns no text — many terminals —
  automatically capture via a synthetic Cmd-C on mouse-drag end, restoring
  your clipboard afterwards)
- `actions[]`: `{id, title, symbol (SF Symbol), prompt, model, max_tokens,
  output, url_template}` — prompt templates support `{{selection}}` and
  `{{app}}`; `model` is a llama-router alias (`daemon`, `ornith`, `qwopus`,
  `lfm2`, `lfm3`, …)
- `output`: `view` (stream into result panel) | `copy` | `openurl`
  (`url_template` with `{{selection}}`, URL-encoded) | `replace` (write the
  result back into the source app via Accessibility — app-dependent, opt-in)
  | `ask` (opens an input seeded with the selection)

Default actions: Translate, Explain, Summarize, Refine, Fix Grammar,
Extract JSON, Search, Copy, Ask…

## Quick Paste Window

Press **⌥⌘P** (or menu-bar icon → *Quick Paste Window*) anywhere: a window
opens pre-filled with the current selection (or your clipboard contents),
with the action palette as buttons and a result pane below. Copy text
natively anywhere — including terminals where Accessibility capture is
unavailable — then ⌥⌘P, pick an action. Press ⌥⌘P again or Esc to close.
This is the recommended workflow in terminals.

## Notes

- Secure/password fields are always suppressed; blacklisted bundle IDs
  (e.g. password managers) never trigger the toolbar.
- Result panel: Copy / Replace (when the action allows) / Pin / Close;
  Esc closes; frame size+position are remembered; clicking outside closes
  unless pinned.
- Menu-bar icon (🔍 text) → Enabled toggle, Reload Actions, Open Config,
  Quit.
- Logs: `~/Library/Logs/selection-daemon.log`.
- Uninstall: `launchctl bootout gui/$(id -u)/com.localweave.selectiondaemon`,
  remove the LaunchAgent plist and `~/Applications/SelectionDaemon.app`.

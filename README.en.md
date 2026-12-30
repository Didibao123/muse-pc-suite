[中文](README.md) | English

# Muse PC Suite

A safe local execution layer for Muse: let Muse operate your Windows PC safely.
A local agent (Muse's "local hands") plus a graphical control center.
Muse calls the agent over a private network (loopback / Tailscale / LAN) to read and
write files, run commands, take screenshots, and operate the GUI;
you watch status, manage permissions, approve confirmations, and review the audit
log in the control center.

This project is primarily for Muse users; an MCP compatibility entry point is also
included, so other MCP clients can connect too (see docs/mcp.md).

> This is a personal, self-built tool and is still evolving. v0.9 has been deployed
> on the author's Windows PC and verified item by item on real hardware
> (confirmation blocking, click chain, DPI, watchdog alerts, MCP, exe packaging, etc.);
> remaining items that need user cooperation are listed under
> "Status and remaining items".

## Why use it: the benefits, one by one

Muse has its own computer in the cloud, but it cannot touch the PC on your desk.
Installing this project gives Muse a pair of "local hands", and gives you a control
center you can see and govern. Every claim below can be checked in the code or the
tests; items verified on real hardware and items still awaiting confirmation are
labelled separately, and nothing unimplemented is presented as done.

**What Muse can do** (agent endpoints, each mapped to code)

- Read/write files in allowlisted directories, list directories, chunked
  upload/download (`/files/*`)
- Run shell commands (resident PowerShell pool, `/exec`), launch programs (`/launch`)
- Take screenshots (including region cropping, `/screenshot`), OCR text on screen
  (`/ocr`, requires Windows' built-in WinRT OCR to be available), read/write the clipboard
- Operate the GUI: window list, UI tree, click by control, wait for a control to
  appear, minimize windows (`/ui/*`, needs the external FlaUI bridge — see
  "GUI capability tiers"), batch actions, macro recording/playback
- Self-check and metrics: one-shot subsystem health check (`/selfcheck`), latency
  and today's action count (`/metrics`)

**Safety governance: not just "can operate", but "operates under control"**

- Directory allowlist: Muse can only touch directories you open up; symlink escapes
  are rejected
- Permission tiers read / write / shell / gui / unsafe, only read on by default;
  enable a tier when you need it. Sensitive actions require per-action confirmation,
  expiring after 5 minutes; no approval, no execution
- Dry-run mode: run an uncertain flow in record-only mode first, look it over,
  then let it execute for real
- Screen check before clicking: if the target region has drifted, the click is
  abandoned rather than blind; the borrowed mouse pointer returns to its original
  position after clicking (cursor restoration verified on real hardware); real input
  for the double-Esc stop hotkey still awaits user-assisted confirmation
- Undo stack: reversible file actions can be undone in one step; emergency stop
  time-boxes a freeze of non-read actions through the governance channel
  (write/shell/GUI etc., 60s by default, resumable in the control center);
  read-only listing/reading still works
- The audit log records only character counts for sensitive fields (commands,
  file contents, typed text); metadata such as action type, paths, and
  window/control names is recorded, sensitive content itself is not
- Budget-cap accounting is wired into the main flow (unlimited by default; daily/total
  caps block when exceeded); request anti-replay is an optional switch, off by default

**Zero passwords**: you never type any PIN or password. Connecting uses a
pairing code: the wizard shows an 8-character code, you tell Muse, it
submits, and you approve on the PC. The main key is a shared secret between
Muse and your PC, generated and saved automatically; you never need to see
or remember it. It exists to stop someone else
from impersonating Muse to connect to your PC, not as a gate in front of you.
If you suspect a leak, rotate it in one click in the control center; the old key is
invalidated immediately.

**Control center: you can let go because you can see**

A five-page graphical panel (Overview / Projects / Permissions / Actions / Settings):
connection status, agent latency, and today's action count at a glance; permission
switches, the confirmation queue, and audit records all live in the panel;
emergency stop freezes non-read actions in one click (time-boxed). The status floatball is off by
default; turn it on if you want it (its real on-screen display has been verified by
screenshot on real hardware; a real press of its stop button still awaits
user-assisted confirmation).

**Simple deployment, no public exposure**

- The target form is a double-click exe: the wizard auto-generates the key and safe
  default config (read-only, per-action confirmation), detects Tailscale, shows the
  connection address, and can optionally enable start-on-login.
  **Current status: the exe has been packaged successfully on a real Windows machine
  and the wizard's first run verified**; repackaging with the latest fixes and a
  from-scratch deployment check in a clean environment are still being wrapped up.
  You can also use the source version (Python 3.10+; the agent core has zero
  third-party dependencies, screenshots/OCR additionally need Pillow/WinRT —
  see "GUI capability tiers") or have your Muse deploy it by following SKILL.md
- Binds only to loopback/Tailscale/LAN addresses, refuses to bind publicly without
  explicit permission, and creates no public tunnel; the trade-off is that remote
  use requires installing Tailscale and signing in (free)
- The unsigned exe triggers a SmartScreen "unknown publisher" prompt and must be
  allowed manually; the source is fully public, so you can package it yourself to reproduce it

**Bundled MCP entry point**: MCP clients such as Claude Code and Cursor can also
connect via `agent/mcp_server.py`, with the same safety governance preserved and
confirmation approval not exposed for MCP clients to approve themselves. The MCP
handshake and calls have been verified on real hardware; third-party client
integration still awaits per-client confirmation. The primary scenario remains Muse.

## How is this different from the official Muse Windows app?

The official Muse Windows app pairs your PC as a device; Muse looks at the screen
and clicks windows to operate apps, the browser goes through the official plugin,
and permissions are managed in the official settings. Its advantages are real:
official support, zero third parties, nothing to maintain yourself. This project
does not replace it; the two take different routes:

- **How it operates**: the official app mainly looks at the screen and clicks the
  interface; this project is a structured interface (file read/write, shell, click
  by control) — fast path first, interface operation as fallback — so batch and
  script-level tasks don't need cell-by-cell clicking.
- **What it can reach**: in the official app, terminal and VS Code/Cursor windows
  are neither visible nor controllable, and file/script-level control is limited;
  this project reads/writes allowlisted files, runs commands, and builds directly
  through its interface, regardless of whether a window is visible.
- **Governance**: official permissions are managed in the official settings; this
  project brings its own directory allowlist, permission tiers, per-action
  confirmation, audit, undo, and control-center panel — every step visible and governable.
- **Extensibility**: this project is open source and modifiable, with an MCP entry
  point other clients can use; the trade-off is that it is unofficial, remote use
  needs Tailscale, and you maintain and update it yourself.

Choosing: for occasional clicking and looking at the screen, the official app is
enough; to use it long-term as productivity infrastructure — builds, batch jobs,
installing software, file engineering — use this project. The two can run side by
side with a division of labor and do not conflict.

## How is this different from MuseLink?

[MuseLink](https://github.com/Aenvo/MuseLink) is a mature open-source project
in the same space (MIT, Rust + Tauri): it connects through Muse's official
custom connector and focuses on file read/write, write-restricted sandboxed
commands, and dispatching tasks to local coding agents (Claude Code, Codex,
etc.) with Git-evidence review. It supports multiple devices, independent
tokens per Muse, Windows / Linux / macOS, and a multilingual UI. Its
connection route is more official, its sandbox more mature, and its platform
coverage broader — all areas where this project currently trails it.

The positioning difference in one line: **MuseLink is "remote task dispatch +
files and commands"; this project is "remote hands + eyes"**.

- **What it operates**: MuseLink does not click your desktop interface or look
  at your screen; work happens through files, commands, and local-agent
  collaboration. This project additionally operates the desktop for real —
  screenshots, OCR, clicking by control, launching apps — including software
  with no API such as WeChat DevTools, with a Dynamic-Island-style floatball
  showing what it is doing in real time.
- **Connection route**: MuseLink goes through the official custom connector
  plus Tailscale Funnel/Serve or a Cloudflare tunnel; this project keeps the
  pairing-code flow and adds an official-connector entrance (Streamable HTTP
  MCP, same 18 tools) where the user picks the exposure: off (default) /
  private network (Tailscale Serve, Tailnet only) / public (Funnel or own
  tunnel, second confirmation required). The token goes through Muse's
  secure credential card, never chat. Real Muse connector registration is
  pending real-machine verification.
- **Safety model**: MuseLink runs commands in a write-restricted sandbox with
  tokens graded by folder and risk tier; this project offers an optional
  sandbox mode for command execution (writes limited to the allowlisted
  workspace, sensitive env vars stripped, fail-closed with no silent
  downgrade) or direct execution, plus allowlist, permission tiers,
  per-action confirmation, dry-run, undo and audit. **New Windows
  installs default to sandbox (two gates)**: the restricted-token
  sandbox was verified on real hardware (Y9000P, Win11,
  2026-12-30) through the formal /exec channel — the PowerShell
  child runs, workspace writes succeed, reading the agent key is
  denied, and writing outside the workspace is denied with no file
  created. The verified label is evidence-gated: `strength()`
  re-checks the agent-directory and key-file DACLs on every call,
  and any broad grant, NULL DACL or unreadable DACL drops it back
  to `windows-restricted-token-unverified` (raised to unsafe), so
  loosening the ACL revokes the label automatically. The
  first-run wizard tightens the install/data folder ACLs with
  icacls: inheritance removed, Everyone / Authenticated Users /
  BUILTIN\Users / RESTRICTED and every other non-keep principal
  removed, leaving only you + SYSTEM + Administrators, verified
  by re-reading the DACL (Everyone is a sandbox restricting SID,
  so without this a sandboxed child could read the master key);
  removal targets are enumerated by DACL SID with the current
  user excluded by SID, never by icacls display names (localized
  or garbled names must not strip the owner's grant). The default
  logic requires both the verified ACL tightening and the
  real-hardware sandbox verification (now satisfied); a failed
  tightening keeps direct and is shown in the wizard, and
  existing configs are never flipped. Explicitly switching to
  sandbox stays fail-closed (the command does not run, never a
  silent downgrade to direct). Linux bubblewrap write restriction is verified, and new
  POSIX installs default to sandbox.
- **Form and cost**: MuseLink is a native three-platform desktop app; this
  project is Windows-only, agent core in zero-third-party-dependency Python, simple to modify — at the
  cost of platform coverage and maturity.

Choosing: for official-connector access, sandboxed commands, dispatching to
local coding agents, or multi-platform/multi-device, choose MuseLink; for
Muse truly operating the Windows desktop interface with every step visible
and governable in the panel and floatball, choose this project. The two have
different positioning and do not replace each other; this project is also
borrowing its official-connector and sandbox ideas (see roadmap backlog).

## Compared with similar projects

Only publicly checkable facts are stated, without disparaging others; items of this
project not yet verified on real hardware are labelled above.

| | Muse PC Suite (this project) | Official Muse Windows app | MuseLink | DeskBridge | muse-local-gateway | muse-local-agent | Screenshot-only approaches |
|---|---|---|---|---|---|---|---|
| Form | Agent + control-center panel + SKILL.md | Official paired device, looks at screen and clicks windows | Desktop app (Rust + Tauri) + official custom connector | Desktop app + token bridge | Skill + Docker sandbox | SKILL.md recipe | Screenshots + vision-model clicking |
| Connection route | Pairing code + official connector, user-chosen exposure (off/private/public, off by default) | Official pairing | Muse official custom connector + Tailscale Funnel/Serve or Cloudflare tunnel | Token bridge | Docker + Tailscale ACL | Windows-MCP + SSH assembled | Vision-model API |
| Deployment | Exe wizard (packaging verified on real hardware) / source / Muse installs via skill | Official install and pairing | Installer/portable package + entry point and token setup | Prebuilt zip, double-click | Install Docker + configure Tailscale ACL | Muse assembles Windows-MCP+SSH following the recipe | Install an agent and give it a vision-model key |
| GUI operation | Yes (screenshots need Pillow, bundled in the exe; UI tree / control clicking needs the external FlaUI bridge, not bundled) | Yes (clicks windows; terminal/IDE windows not visible) | No desktop clicking (files/commands/agent dispatch) | Yes (files/scripts/deep control) | No, sandbox commands only | Yes (via Windows-MCP) | Yes, but guessing coordinates from pixels |
| Command sandbox | Optional sandbox/direct (new Windows installs default to sandbox: restricted token hardware-verified + wizard ACL tightening, two gates, failed tightening keeps direct; verified label evidence-gated; POSIX defaults to sandbox) | — | Write-restricted sandbox (three platforms) | See its repo | Docker container sandbox | Depends on the assembled components | Depends on implementation |
| Safety governance | Allowlist + permission tiers + per-action confirmation + dry-run + undo + audit | Permissions in official settings | Independent tokens + folder grants + risk-tier approval | Token + binding scope | Single folder + container sandbox | Depends on the assembled components | Depends on implementation; often prompt-based confirmation |
| Agent collaboration | Task-dispatch Beta (no DAG/worktree, results pending user confirmation, not yet real-hardware-verified) | None | Dispatch to local coding agents + Git-evidence review | See its repo | None | None | None |
| Platforms | Windows | Windows | Windows / Linux / macOS | Windows | Cross-platform (Docker) | Windows | Mostly cross-platform |
| Visibility into what's happening | Control-center panel + Dynamic-Island floatball + metrics + emergency stop | Official interface | Desktop app + cross-device remote approval page | Desktop app interface | Log files | No unified panel | Status-floatball-style designs |
| Dependencies | Agent core zero third-party deps; screenshots/OCR need Pillow/WinRT (bundled in exe); control clicking needs external FlaUI bridge; panel needs PySide6; remote use needs Tailscale | Official service | Tailscale or Cloudflare entry point | Prebuilt package | Docker Desktop | Multiple external components | Vision-model API cost |
| Maturity | v0.9 real-hardware acceptance done, wrapping up | Official product | Multiple releases, active community | Multiple releases already | Community project | Community recipe | SayHand and similar iterating fast |

One-line guide: occasional clicking, use the official app; official-connector
access, sandboxed commands and agent dispatch, MuseLink is more mature;
sandbox commands only,
gateway is less hassle; a ready-made double-click package, DeskBridge is more
mature; if you want Muse to truly operate your PC with every step visible and
governable, this project's governance and panel are built for that scenario — at
the cost of being unofficial, needing Tailscale, and self-maintenance.

## Demo

<!-- Maintainer note: the 7 screenshots in this section are binary files
     (docs/images/*.jpg, ~266 KB total) and must be committed as binaries;
     if the push channel cannot carry binaries, these image links will break
     until they are added via git push or the GitHub web upload. -->

| Overview | Permissions | Actions (pending confirmations + audit) |
|---|---|---|
| ![Overview](docs/images/overview.jpg) | ![Permissions](docs/images/permissions.jpg) | ![Actions](docs/images/actions.jpg) |

| Projects | Settings | Settings (dark) |
|---|---|---|
| ![Projects](docs/images/projects.jpg) | ![Settings](docs/images/settings.jpg) | ![Dark](docs/images/settings-dark.jpg) |

Status floatball in its pending-confirmation state (rounded capsule, by default
parked top-center of the screen in a Dynamic Island style, expanding downward while
staying centered; draggable, snaps to edges on release, resizable by dragging the
bottom-right corner, position and size remembered, default position restorable from
Settings; while working it shows the current action and elapsed time, and clicking
expands recent actions / today's count / latency; off by default, enable in
Settings): ![Floatball](docs/images/floatball-confirm.jpg)

## Architecture

```
Muse ──(private-network HTTP + X-Key)──▶ agent/agent.py ──▶ files / shell / screenshots / GUI
                                            ▲
Control center center/app.py ───────────────┘  status · permission switches · confirmation queue · audit
```

- `agent/` local agent: core has zero third-party dependencies (pure standard
  library; screenshots/OCR/control-clicking are optional tiers, see "GUI
  capability tiers"), binds 127.0.0.1 only by default.
- `center/` control center: PySide6 five-page interface (Overview / Projects /
  Permissions / Actions / Settings).
- `agent/client.py` Muse-side client (optionally connects through an HTTP CONNECT proxy tunnel).
- `agent/deploy.py` / `agent/acceptance.py` deployment rollback and real-hardware acceptance scripts.
- Module breakdown, request lifecycle, and safety boundaries: see [docs/architecture.md](docs/architecture.md).

## Feature list

- File read/write (directory allowlist, symlink-escape rejection), shell (resident
  PowerShell pool), screenshots (region cropping + perceptual-hash increments),
  GUI click/input, batch actions
- Permission tiers read / write / shell / gui / unsafe, per-action confirmation
  queue for sensitive actions (5-minute expiry)
- Screen check before clicking (target-region drift abandons the click), GUI
  dry-run mode (records only, does not execute)
- No mouse stealing (borrowed pointer, restored after clicking, auto-pause when the
  user takes over), stop-hotkey logic, status floatball (off by default); the
  floatball's real display has been verified on real hardware, the low-level-hook
  double-Esc still awaits user cooperation
- Privacy audit log (sensitive fields recorded as character counts only;
  paths/window metadata is recorded), request
  anti-replay (optional switch, off by default); budget-cap accounting wired into
  the main flow (unlimited by default, over-limit blocked with 402)
- Key bound to origin, disconnect tombstone invalidation, one-click rotation;
  config validation and automatic recovery from a broken config
- Self-check endpoint, performance metrics, action undo stack, macro
  recording/playback, clipboard/file bridge; replay buffer wired into the screenshot
  main flow (off by default; when on, stores changed frames with a memory cap)
- Deployment backup/rollback (full recursive copy incl. core/, backups exclude
  secrets, rollback never deletes the live directory); the watchdog starts with
  the launcher by default (exe and source alike) and auto-restarts the agent
  after repeated health-check failures — on Windows a port in TIME_WAIT can
  delay rebinding and the watchdog keeps retrying; the exe watchdog's
  self-healing is verified in the smoke test; the tray icon is an optional component requiring
  pystray/Pillow installed separately, silently skipped if absent
- MCP compatibility entry point (stdio, standard-library only, bundled): other MCP
  clients can connect too, safety governance preserved as-is, confirmation approval
  not exposed to MCP (see docs/mcp.md)

## Approval tiers: per action / session / allow all

Whether writes, commands, and clicks wait for your nod one by one is
your choice in the control center Settings page ("Approval mode").
All three tiers switch instantly and every switch is audited:

| Tier | Behavior | Who it suits |
|---|---|---|
| **Per action** (`per_action`, default) | Every action that needs confirmation queues up; you approve or reject it in the control center, on the phone approval page, or on the float ball, after seeing a redacted summary (type, full target path, command head, source, risk and reasons, expiry countdown). Unapproved actions expire after 5 minutes and never run | New users; the everyday default |
| **Session** (`session`) | After you approve any one action yourself, further confirmable actions run directly for 30 minutes; when the window lapses or you switch away, per-action confirmation resumes immediately. The first approval is always yours — the window never opens itself | A long chain of work where popups keep interrupting |
| **Allow all** (`allow_all`) | Confirmable actions run directly with no per-action prompt. Turning it on asks for a second confirmation and shows a persistent warning bar; the audit log still records everything, and one click back to Per action turns it off | Fully trusted, unattended batch work |

Three hard boundaries no tier bypasses:

- **Main-key channel only**: pairing-issued bound credentials and
  official-connector tokens always confirm per action, unaffected by
  Session/Allow all — a leaked remote token can never ride your
  blanket approval.
- **Permission tiers and the allowlist still apply**: Allow all only
  waives confirmation, it does not grant permissions. Disabled
  write/shell/gui/unsafe tiers still return 403, paths outside the
  allowlist are still refused, non-read actions still freeze during
  an emergency stop, and budget caps still block.
- **Bad config falls back to the strictest tier**: an `approval_mode`
  that is not one of the three is treated as per-action, so a typo
  can never switch confirmation off.

There is also a finer "low-risk session grant": when approving a
low-risk write/GUI action you may grant same-category low-risk
actions a time-boxed pass; shell/unsafe and anything with risk
reasons can never use it. It is separate from the Session tier;
both stay closed until you approve something yourself first.

## Sandbox vs direct execution: where commands run

Shell commands run one of two ways, switched in Settings ("Command
execution mode") and independent of the approval tiers (the sandbox
governs *what a command can touch*; approval governs *whether you
are asked first*):

| | Sandbox (`sandbox`) | Direct (`direct`) |
|---|---|---|
| Privilege | Commands can only write inside allowlisted workspaces; sensitive environment variables (names containing KEY/TOKEN/SECRET/PASSWORD etc.) are stripped, HOME/TEMP point inside the workspace | Runs with your full user privileges, like your own PowerShell |
| Compatibility | Commands that must write system folders/registry or install software will fail | Best; everything runs |
| On failure | **If the sandbox cannot be established, the command does not run** (fail-closed) and never silently downgrades to direct | Not applicable |
| Shape | One-shot process per command, timeout kills the whole process tree, output capped | Resident PowerShell pool; state (variables/cwd) persists across commands, faster |

Defaults: a fresh Windows install defaults to sandbox when both
gates pass — the wizard tightened and re-verified the install/data
directory ACL, and the restricted-token sandbox is real-machine
verified (2026-12-30, author's Win11 PC through the formal `/exec`
channel: workspace write succeeded, reading the agent key was
denied, writing outside the workspace was denied). If tightening
fails the install stays on direct and the wizard says so. Existing
configs never flip on upgrade. Fresh POSIX installs default to
sandbox (bubblewrap write restriction verified; without bubblewrap
the strength is honestly labelled `weak` and raised to unsafe
confirmation, never dressed up as a hard boundary).

The `verified` label is evidence-gated, not a one-time claim: every
strength check re-reads the DACLs of the agent directory and key
file; any broad-principal grant, NULL DACL, or unreadable DACL
drops it back to `windows-restricted-token-unverified` and raises
commands to unsafe per-action confirmation — loosening the ACL
later revokes `verified` automatically. The sandbox does not
replace approval: under the default per-action tier, shell/unsafe
inside the sandbox still asks you first.

## Phone remote approval: approve away from the PC

Off by default. Turn on "Remote approval (phone browser)" in
Settings, tap "Generate binding code", open the approval address
shown there in your phone browser and enter the code (8 characters,
10 minutes, single use, void after 5 wrong attempts). You then see
the same redacted summaries of pending actions and can approve or
reject them; the approval session expires after 1 hour, and turning
the switch off invalidates all bound phone sessions immediately.

Separation of duties: an approval session is its own credential
class — agent keys (main or bound) cannot mint binding codes and
cannot decide in place of a phone session, so Muse cannot approve
its own queued actions. Phone-approved actions are re-checked
against the source credential's permissions and allowlist before
running; if that credential was revoked, nothing executes. The
phone must reach the agent address (same Tailscale network or LAN);
the approval page is only ever served on intranet addresses, never
exposed publicly. Automated tests cover binding, expiry, and
anti-self-approval; a step-by-step real-phone browser acceptance is
not separately recorded, so verify binding and approval once on
first use.

## Float ball (Dynamic Island): see what Muse is doing

The status float ball is off by default (it occupies screen space;
you opt in) and is enabled in Settings. It is a rounded pill that
rests at top center by default, Dynamic-Island style, and expands
downward while staying centered:

- **State at a glance**: idle / running (current action and elapsed
  time) / N awaiting confirmation / stopped / agent offline / wrong
  key, with matching colors and text.
- **Click to expand**: recent actions, today's action count, agent
  latency, pending count; pending actions can be approved/rejected
  right on the ball, with the same summary as the control center.
- **Stop/resume buttons**: one-tap emergency stop (time-boxed
  freeze of non-read actions) and resume, without switching to the
  control center; `Ctrl+.` is the equivalent global shortcut.
- **Stays out of the way**: draggable, snaps to the nearest screen
  edge on release (snapping can be turned off), bottom-right drag
  resizes it (0.8–1.6x), position and size are remembered, and
  Settings can restore the default position; outside the rounded
  corners it is transparent and click-through.

Real-machine status: the ball's actual display and pending state are
screenshot-verified; a real tap on its stop button still awaits
user-assisted confirmation (the stop logic has unit tests and
`/admin/stop` itself is verified on real hardware). Until then, do
not treat it as your only emergency stop — the control center and
`Ctrl+.` are ready alternatives.

## Official connector, two modes: native Muse calls beyond pairing

Pairing codes solve "how does the credential first reach Muse
safely"; the official connector solves "how does Muse call natively
afterwards". The agent serves a Streamable HTTP MCP entrance
(`POST /mcp`, the same 18 tools as the stdio version, no
approve/admin tools), and you pick the exposure in Settings. It is
off by default:

| Mode | Exposure | How to enable |
|---|---|---|
| Off (default) | `/mcp` does not respond (404); nothing new is exposed; pairing works as usual | Nothing to do |
| LAN (`lan`, recommended) | Reachable only inside your Tailnet; invisible to public scans | Run `tailscale serve --bg --set-path=/mcp http://127.0.0.1:<mcp-port>/mcp` on the PC and register the MagicDNS HTTPS address plus `/mcp` as the connector |
| Public (`public`) | Publicly reachable, guarded by the connector token, rate limits, and per-action confirmation; enabling needs a second confirmation | `tailscale funnel --bg --set-path=/mcp http://127.0.0.1:<mcp-port>/mcp` or your own tunnel |

Hard rules: forward only the dedicated `/mcp` port (main port + 1 by
default), **never the agent's main port** — that would expose
`/admin`, `/pairing`, and `/exec` too. The agent itself never opens
a tunnel or changes its bind address; exposure is an act you perform
yourself. Tokens are generated in the control center, shown once,
and entered through Muse's secure entry card, never in chat; the
main key and pairing credentials are always rejected at the
connector entrance; tokens are revocable, read-only by default with
everything else per-action confirmed, and rate limiting is per-token
plus global (a flood of bad tokens cannot lock out the legitimate
one). Real-machine status: Tailscale Serve mounting only `/mcp` is
re-verified (Tailnet-only, handshake/tool list work with a token,
other paths 404, no-token requests all 401); Funnel public mounting
and registration in a real Muse account await verification.

## MCP entrance (bundled): other clients can connect too

The main scenario is Muse calling directly over the intranet; no MCP
needed. The bundled entrance `agent/mcp_server.py` (stdio, zero
third-party dependencies, hand-written minimal JSON-RPC) lets Claude
Code, Cursor, DeepSeek Harness, and other MCP clients use the same
governance: all 18 tools (`pc_health`, `pc_selfcheck`, `pc_metrics`,
`pc_list_files`, `pc_read_file`, `pc_write_file`, `pc_exec`,
`pc_screenshot`, `pc_ui_windows`, `pc_ui_tree`, `pc_ui_click`,
`pc_ui_wait`, `pc_launch`, `pc_clipboard_get`, `pc_clipboard_set`,
`pc_ocr`, `pc_confirmations`, `pc_undo`) forward to the agent's own
endpoints, with allowlist/permissions/approval/audit fully in force.
Actions needing confirmation return `pending_confirmation` and do
not run; approval and admin endpoints are deliberately not exposed
as tools, so a client cannot approve itself. Configuration examples
are in [docs/mcp.md](docs/mcp.md). The MCP handshake and calls are
real-machine verified; onboarding each third-party client is still
to be confirmed one by one.

## Six recent improvements (2026-12-30; unverified items marked)

All six have landed in source and tests; unless noted, they have not
yet been verified item by item on the author's Windows machine and are
not claimed as real-hardware-verified.

1. **Audit hash chain**: each audit record carries a hash anchor to the
   previous one, so tampering with, deleting or inserting records in
   the middle is detectable by verification; legacy (unchained) logs
   are anchored via a legacy prefix, and cleanup/rotation keeps the
   anchor so the chain never breaks. Covered by
   `agent/test_audit_chain.py`.
2. **Bilingual UI (Chinese/English)**: the control center and the
   first-run wizard support Chinese / English / follow-system
   (`auto/zh/en`); switching in Settings takes effect immediately and
   persists; missing translations fall back to Chinese. The wizard
   carries a mirrored translation table; shared strings are locked
   consistent by tests.
3. **Accessibility**: `Ctrl+.` emergency stop; with a confirmation card
   focused, `Ctrl+Y` approves and `Ctrl+N` rejects (inactive when
   focus is outside the card, to prevent accidents); main text and
   button contrast meets WCAG AA (>= 4.5:1; tokens in
   `docs/design-system.md`); visible keyboard focus rings, and
   accessible names on toggles and approve/reject buttons.
4. **Performance** (local benchmarks, relative): file-index refresh
   125.6 -> 33.4 ms; search with roots 89.1 -> 0.87 ms; audit tail
   read 15 -> 0.63 ms; control-center refresh ~80 -> ~1.7 ms per pass
   (visible-page-only refresh, signature caching to skip rebuilds,
   search debouncing).
5. **Agent task dispatch (Beta)**: tasks can be dispatched to the local
   agent; the Actions page lists their status, and results stop at
   "pending user confirmation" for you to confirm or reject before
   they count. Boundaries: no DAG orchestration, no worktree
   isolation; anti-self-approval rule — a task created by admin may
   be confirmed by admin, but a bound-token creator cannot approve
   its own task. Beta; end-to-end real-hardware verification pending.
6. **Multi-device naming**: each PC can be named (shown and renamed on
   the Overview/Settings pages; if the backend is not ready it falls
   back to the local hostname, and a failed rename says explicitly
   that nothing changed), so multiple devices stay distinguishable.
   Naming and listing only — no remote orchestration.

## GUI capability tiers (clean-environment reality)

The agent core (files/shell/launch/pairing/permissions/audit) uses only
the Python standard library. Seeing and clicking the screen comes in
three tiers; a missing tier disables only itself with an explicit
error. The wizard and `python agent/setup_gui_deps.py --check` report
each tier honestly:

| Tier | Needs | exe | Source |
|---|---|---|---|
| Screenshots (`/screenshot`) | Pillow | Bundled into MusePCAgent.exe | `python agent/setup_gui_deps.py` |
| OCR (`/ocr`) | Pillow + WinRT OCR bindings + Windows OCR engine | Bundled into MusePCAgent.exe (clean-environment verification pending) | Same (Windows only) |
| UI tree / control clicking (`/ui/*`) | External FlaUI bridge process (127.0.0.1:8100) + bridge key file | **Not bundled** (separate .NET component, no source in this repo); deploy separately | Same |

Without the FlaUI bridge, `ui_*` actions return an explicit error;
screenshots plus coordinate clicking still work.

## Security model

- **Zero public exposure**: binds 127.0.0.1 only by default; for remote use, bind
  the Tailscale/LAN interface IP. Binding 0.0.0.0 without an explicit
  `allow_public_bind` is refused at startup. The official-connector entrance is
  off by default and user-chosen (LAN Serve / public Funnel with a second
  confirmation); even then only `/mcp` on its own port is exposed — pairing,
  approval, admin, and execution endpoints are not on that port.
- **Key and pairing**: the main key travels in the `X-Key` header, is
  generated locally with tightened permissions, and never enters logs, the
  repository, or chat. New users pair with a code: 8 characters stored only
  as a hash, 10-minute expiry, one-time, locked after 5 wrong attempts,
  rate-limited; claiming only creates a pending request, and a revocable
  bound credential (origin-bound, read-only by default, everything else
  per-action confirmed) is issued only after local approval, delivered
  exactly once, never stored in plaintext.
- **Least privilege**: only read is on by default; enable the rest as needed in the
  control center. Approval is per-action by default (Session/Allow all are
  user-chosen; pairing/connector tokens always confirm per action — see
  "Approval tiers").
- **Auditable**: main actions enter the audit log (sensitive fields as character
  counts only; path/window metadata is recorded); emergency stop time-boxes a
  freeze of non-read actions, reads still work.
- Memory anti-injection: preferences/memory are extracted only from the user's own
  words; screen and web content never enters memory.

## Deployment: double-click exe (main path)

Download the portable package, unzip, and double-click `MusePCSuite.exe`: the
first-run wizard auto-generates the main key and safe default config (read-only,
per-action confirmation, no public binding), detects Tailscale, shows the
connection address and a **pairing code**, and can optionally enable
start-on-login; then the agent runs in the background and the control center
opens. Zero passwords, no Python needed.

Connecting your Muse takes four steps, and you only do these four:
**download and double-click → install Tailscale and sign in → click
"复制给 Muse 的话" (copy the message for Muse) in the wizard and paste it
to Muse, no hand-copying the address or code → approve on the PC**. The
code expires in 10 minutes, works once (send it promptly after copying;
the wizard and control center show a countdown and auto-refresh an
expired code — copy again after a refresh; no refresh while a pairing
request awaits local approval),
and grants nothing by itself — after Muse submits
it, you must approve in the control center before it receives a revocable
bound credential (not the main key; read-only by default, everything else
per-action confirmed). The main key is never sent or shown.

> Status: the exe has been packaged successfully on a real Windows machine (three
> exes + portable zip), and the wizard's first run and single-instance behavior
> have been verified; repackaging with the latest fixes and a from-scratch
> deployment check in a clean environment are still being wrapped up, and before a
> Release is provided you can also use the source path below. The unsigned exe
> triggers SmartScreen "unknown publisher" (click "More info → Run anyway"), and
> antivirus false positives happen occasionally — the source is fully public and
> you can package it yourself to reproduce it; see [docs/build.md](docs/build.md).

## Have your Muse install it (recommended)

No need to read the deployment docs yourself. Send your Muse this repository link
and say:

> Following this repository's SKILL.md, deploy Muse PC Suite to my PC, and verify it for me when done.

Muse will handle it per [SKILL.md](SKILL.md): it takes care of connection,
configuration, and verification; you only download and double-click, install
Tailscale and sign in, click "复制给 Muse 的话" and paste it to Muse, and
approve on the PC. The main key never travels through chat and you never
need to see it.

## Manual deployment (source, alternative)

Quick start below.

```bash
# 1. Agent (Windows or any platform, Python 3.10+; core has zero third-party
#    dependencies; screenshots/OCR: run python setup_gui_deps.py for Pillow/WinRT)
cd agent
cp config.example.json config.json   # adjust bind_host / allowedRoots / permissions as needed
python agent.py                      # first start generates agent-key.txt

# 2. Client self-test (bash syntax; Windows PowerShell: see note below)
MUSE_AGENT_KEY_FILE=./agent-key.txt python client.py health

# 3. Control center (needs PySide6)
pip install PySide6
cd ../center && python app.py
```

Note: the example config's `workspace` allowlist entry is a relative path
resolved against the launch working directory, so start the agent from the
`agent` directory; prefer absolute paths when changing the allowlist, and
never allowlist the agent directory itself (the key file lives there; the
agent centrally refuses to serve its own key file via the file API, but the
allowlist should still be minimal). In Windows PowerShell, step 2 is
`$env:MUSE_AGENT_KEY_FILE="./agent-key.txt"; python client.py health`
(`cp` works in PowerShell as a Copy-Item alias; use `copy` in cmd).

Environment variables: `MUSE_AGENT_HOST` / `MUSE_AGENT_PORT` / `MUSE_AGENT_KEY` /
`MUSE_AGENT_KEY_FILE` (client); `MUSE_AGENT_URL` / `MUSE_AGENT_DIR` /
`MUSE_PC_PROJECTS_FILE` (legacy `MUSE_CENTER_PROJECTS_FILE` still read) / `MUSE_FLAUI_EXE` (center). For remote use, set
`bind_host` and the client host to your Tailscale/LAN IP.

## New-user pairing, step by step (you do four things)

First connection needs no technical knowledge. You do four things;
Muse does the rest by following [SKILL.md](SKILL.md):

1. **Download and double-click**: unzip the portable package and
   double-click `MusePCSuite.exe`. If Windows shows the blue
   SmartScreen prompt, choose "More info -> Run anyway" (the program
   is unsigned, not flagged as malware; use the source version if
   that bothers you). The first-run wizard generates the main key and
   safe defaults (read-only, per-action confirmation, no public
   bind); you only pick the allowlist folders Muse may touch (a
   dedicated work folder is best — not a whole system drive), read
   the permission notes, and optionally enable start-on-login.
2. **Install Tailscale and log in**: the hard prerequisite for remote
   use (a private line between you and Muse, nothing exposed
   publicly). Install from tailscale.com/download and log in with
   the same account Muse uses; the wizard detects it and binds the
   intranet address automatically, or binds locally with guidance
   until it is installed — just reopen afterwards. Skip this only
   for local/LAN use; cloud Muse usually cannot reach your LAN.
3. **Send Muse the message**: on the wizard's connection step, tap
   "Copy message for Muse" and paste the whole text to your Muse
   (it contains the address and pairing code; no hand-copying). The
   code is 8 characters, valid 10 minutes, single use, with a
   visible countdown; on expiry a fresh code is generated
   automatically — copy again before sending. It does not refresh
   while an approval is pending. The main key is not in that text
   and you never send or even view it.
4. **Approve on the PC**: after Muse submits the pairing, a request
   appears on the control center Actions page; check the source and
   tap "Approve pairing". Until this step the code itself grants
   nothing; afterwards Muse holds a revocable bound credential (not
   the main key; read-only by default, everything else per-action
   confirmed, bound to its source address), revocable anytime on
   the Permissions page, effective immediately.

Once connected, Muse self-checks automatically (health, read-only
directory listing, confirmation-interception probe) and reports the
result; all three must pass before it counts as connected. Suggested
ramp-up: stay read-only for a few days while the panel and audit log
build trust, then open write -> shell -> gui as needed, unsafe only
when required; keep approval per-action, consider Session later.
If pairing fails (expired/locked/rejected), just generate a new code
in Settings and repeat steps 3-4 — never send any key in chat.

## Tests

One command runs everything (agent + center, auto-discovers
`test_*.py`; without PySide6 the center tests are explicitly SKIPPED,
never silently passed; CI uses `--require-all` to force the full set,
and Windows CI also packages the exe bundle and runs a clean-data-dir
smoke, `build_windows.ps1 -SmokeTest`, including killing the agent to
verify watchdog self-healing):

```bash
python run_all_tests.py              # all 39 test files
python run_all_tests.py --list       # list only
python run_all_tests.py pairing      # substring filter
```

Test files (case counts per run output):

- agent (23): test_agent, test_agent_tasks, test_approval,
  test_approval_mode, test_flaui_probe,
  test_audit_chain, test_audit_fixes, test_bugfix, test_connector,
  test_deploy_ci, test_enhancements, test_first_run, test_index,
  test_mcp, test_metrics_detail, test_pairing, test_round2,
  test_sandbox, test_security_audit, test_structure, test_tokens,
  test_update, test_wiring
- center (16, need PySide6; the runner sets
  QT_QPA_PLATFORM=offscreen): test_app_scan, test_audit_ux,
  test_bugfix, test_close_behavior, test_connector_ui,
  test_language_flicker_offline, test_floatball_annotation,
  test_floatball_detail, test_floatball_drag,
  test_floatball_wiring, test_i18n_a11y_perf_features,
  test_pairing_copy, test_pairing_countdown, test_shortcuts,
  test_structure_smoke, test_ui_consistency

Syncing the staging tree from the working copies:
`python sync_staging.py` (reports drift by default, `--apply` to sync;
secrets/runtime state never enter staging).

## FAQ

**Double-clicking the exe shows a blue SmartScreen prompt. Is it a virus?**
No — it is Windows' standard stop for unsigned programs from an
unknown publisher. Choose "More info -> Run anyway". The source is
fully public; build it yourself and check SHA256SUMS if you prefer.
Antivirus false positives happen occasionally with PyInstaller
builds; allowlist the file or use the source version.

**Do I have to install Tailscale?**
For remote use, yes: cloud Muse cannot reach your LAN, and
Tailscale is the private line between you (free), which also keeps
the desktop-control entrance off the public internet. For local or
same-LAN debugging you can skip it and bind 127.0.0.1 / a LAN address.

**Should I send Muse my key?**
No, and you never need to. Connection uses a pairing code plus your
on-PC approval, issuing a revocable bound credential; the main key
is generated and kept on your PC — you don't view, remember, or send
it. Anything asking you to paste a main key/token into chat is
wrong (connector tokens go through Muse's secure entry card).

**Can Muse act without me seeing?**
By default it is read-only plus per-action confirmation: writes,
commands, and clicks need your approval, with a redacted summary on
each card. The five-page control center shows live state, pending
items, and audit; the optional float ball shows the current action
on screen; one tap emergency-stops non-read actions for a
time-boxed freeze. The audit log records character counts for
commands/content and metadata such as paths/windows, for later
review.

**Too many confirmation popups — can there be fewer?**
Yes, three tiers: Session (approve once, covered for 30 minutes) or
Allow all (no per-action prompts, audit still records, switch back
anytime); see "Approval tiers". Pairing/connector tokens always
confirm per action regardless. Start per-action; loosen when ready.

**A command fails inside the sandbox. What now?**
Check whether it wrote outside the allowlist or needs system
privileges (installers and system settings are inherently limited
in the sandbox). For a legitimate need, switch to Direct in
Settings, run it, and switch back. If the sandbox cannot be
established the command simply does not run and never silently
downgrades — that is by design, not a fault.

**Black screenshots / clicks do nothing?**
Usually the agent is running without a desktop session (system
service / Session 0) and cannot see the UI. It must start in your
logged-in desktop session (double-click or login autostart), never
as a system service. UI-tree/control clicks additionally need the
external FlaUI bridge; without it that tier errors explicitly while
screenshot + coordinate clicks still work (see "GUI capability
tiers").

**Cannot connect / timeout / 401 / 403?**
Cannot connect: PC awake, Tailscale online on both ends, the wizard
address is a 100.x intranet IP (not 127.0.0.1), firewall allows it.
401: credential wrong or revoked — generate a new pairing code and
re-pair; never send keys. 403: path outside the allowlist or the
permission tier is off — adjust in the control center, don't work
around it. A global-hijack accelerator can steal Tailscale routes;
disable it or exclude Tailscale and retry. Node jitter also happens;
retry before concluding.

**Port already in use?**
First run auto-increments from 8101; trust the address the
wizard/control center shows. In the source version, change `port`
in `config.json` and sync the client environment variable.

**Can Muse work while the PC is off or asleep?**
No. The agent runs on your PC; power off, sleep, or network loss
disconnects it. Keep the PC awake while it works. The watchdog only
restarts a crashed agent process; it cannot help a powered-off PC.

## Uninstall and rollback

- **Pause temporarily**: quit from the control center or call
  `/admin/shutdown`; remove the login autostart entry (Startup
  folder / scheduled task) to stop auto-starting. Pausing deletes
  neither config nor keys; reopening restores everything.
- **Upgrade rollback**: `agent/deploy.py` backs up the old version
  before deploying (timestamped; backups exclude keys/runtime
  state); one-click rollback never deletes the live directory (the
  old one is kept as `.pre-rollback-*`). Config and keys are
  preserved, so upgrades never reset your allowlist, permissions,
  or approval tier.
- **Remove completely**: quit, then delete the portable folder and
  the data directory (default `%LOCALAPPDATA%\MusePCSuite`, or
  wherever `MUSE_PC_SUITE_HOME` points). No system-level install, no
  leftover service; Pillow/WinRT from the source version live in
  your Python environment (`pip uninstall` removes them). Remove
  the PC from the tailnet or revoke Muse's device authorization
  and the channel is cut; key files die with the folder, voiding
  old keys and bound credentials. If you enabled connector mode,
  also run `tailscale serve reset` / `tailscale funnel reset` on
  the PC and delete the connector in Muse.

## Status and remaining items

v0.9 deployed and verified on real hardware: confirmation blocking / dry-run /
undo / audit / emergency stop, FlaUI real-control clicking and coordinate clicking
(cursor restoration), DPI 150% coordinate hits, elevation probe, real display of
the floatball and annotations, watchdog self-healing and alert push (source
version; the exe watchdog starting with the launcher and
self-healing after an agent kill are smoke-verified), MCP handshake
and anti-replay, macros/clipboard/file bridge/OCR, exe packaging and wizard first
run, and the control center's five pages (including dark mode).

Wrap-up re-verification on 2026-12-30: full PC test suite 34/35 files
passing (only 4 test_sandbox sub-assertions failing, see below);
Tailscale Serve mounting only `/mcp` re-verified (Tailnet only,
initialize/tools/list with a temporary token OK, other paths 404,
repeated no-token requests all 401, temporary token revoked after);
exe repackaged with the latest fixes (sandbox-default gates, new sandbox
code, keep-alive fix) and clean-directory first run walked through
all six wizard steps, pairing-code countdown, one-click copy and
single-instance (second instance exits with code 2), smoke test
including watchdog self-healing.

Remaining, needing user cooperation or wrap-up: a real press of the
floatball stop button, real double-Esc input, the elevation True
branch, per-client integration of third-party MCP clients,
push-to-talk with a real microphone/ASR (not enabled for now; only a
default-off interface is kept), and a real tray confirmation popup.
**The Windows sandbox now runs**: PowerShell children under the
restricted token were verified through the formal /exec channel
(runs, workspace write succeeds, key read denied, out-of-workspace
write denied). New Windows installs default to sandbox when the
wizard ACL tightening verifies, keep direct when it fails, and
explicit sandbox stays fail-closed. Wizard ACL tightening
(install/data folders restricted to you + SYSTEM + Administrators,
removed by SID enumeration and counted only after re-read
verification) has landed; the verified label is evidence-gated,
so a loosened or unreadable DACL drops back to unverified and
raises commands to unsafe.
The six 2026-12-30 improvements (audit hash chain / bilingual UI /
accessibility shortcuts / performance / task-dispatch Beta /
multi-device naming) have landed in source and tests; item-by-item
real-hardware verification is still pending, including end-to-end
task dispatch and English-UI screenshots on a real machine.
`agent/acceptance.py` runs item by item on real
hardware and reports; unverified items output `pending_real_machine` and are not
faked as passing.

## Acknowledgements

The interaction design borrows ideas from the open-source project
[SayHand](https://github.com/Lenfaa/SayHand) (status floatball, no mouse stealing,
screen check before clicking, dry-run mode, memory anti-injection, etc.).
This project uses none of its code; everything is an independent implementation.

## License

MIT (draft, pending the author's final confirmation).

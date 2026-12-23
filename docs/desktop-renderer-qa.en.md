# Packaged renderer QA

🌐 [Español](desktop-renderer-qa.md) · **English**

The `scripts/smoke_desktop_packaged.py` smoke checks Electron + sidecar composition
and acknowledged shutdown without creating a window. A separate native walkthrough
also checks the renderer packaged inside the ASAR:

```powershell
node scripts/qa_desktop_renderer.mjs --exe 'path/to/package/Nexo Desktop.exe' --out 'new-evidence-directory'
```

Run it from a checkout with Node.js 24 and the `desktop/` development dependencies
installed. The executable must be a native package of this product. The script
rejects a document other than the renderer in `app.asar` and does not use
`mock.html`. This walkthrough opens a real window and is intended for a QA host.

## Walkthrough and evidence

Each run creates an independent temporary profile for data, licensing, preferences
and Chromium directories. By default it does not configure a project or invoke a model. It
disables cloud fallback and uses `/status`, a local runtime command.

It checks the sidecar handshake through the real preload, displays and dismisses
onboarding, switches between dark and light themes through Settings, captures Home
and Appearance, checks the compatible protocol version in Diagnostics, sends
`/status` through the composer and waits for the visible response. Finally, it
closes the window and requires a clean exit without forced termination at shutdown.

Automation connects to a Chromium debugging port on loopback selected for that
process. It changes neither the ASAR nor the fuses. The listener belongs only to
the QA instance and disappears when that app closes.

The output directory must be new. It retains three PNGs, `qa-report.json` with
checks and hashes, and `electron.log`. Review logs before sharing: they can contain
local paths. The temporary profile is also retained to investigate failures; its
path is printed on completion. It is separate from the user's profile.

Handshake retries and timeouts appear in the report even if the walkthrough
eventually passes. Successful recovery does not certify stable startup. Read the
functional checks together with the startup results.

## Measurements and budgets

The startup clock begins when the executable is launched, after profile setup,
hashing and QA port reservation. The report separates renderer visibility,
observed handshake and editable UI after dismissing onboarding. It measures the
visible `/status` response when creating the conversation and on a second turn;
this is a local command, not inference latency.

At idle it samples this app's descendant processes: aggregate RSS and private
memory where available. RSS can count shared pages more than once and the sample
is not peak memory. It does not measure usage with a loaded model.

To enforce the versioned Windows x64 regression limits:

```powershell
node scripts/qa_desktop_renderer.mjs --exe 'path/to/package/Nexo Desktop.exe' --out 'new-evidence' --budgets desktop/qa/windows-x64-budgets.json
```

Limits are not recalculated from the result. A missing measurement, an excess or
a sidecar retry causes failure. Without `--budgets`, measurements are collected
only. CI configuration must invoke this command on its own package; the script's
existence does not establish a CI run.

The first command of a new conversation (`/status` from Home) can take much longer than the
following ones. The report keeps `coldCommandEvents`: the bridge events of that command with
their timestamp (`t`, in page ms) and the level and beginning of the sidecar `log` events, to
see which stretch a slow run loses its time in. The walkthrough waits for the event stream to
settle after switching conversation or mode before typing: that reload discards the composer
draft.

## Controlled streaming and large history

`--fixture-model on` adds a deterministic loopback server speaking the Ollama
protocol, with configuration confined to the temporary profile. The app uses its
real adapter, runtime and bridge. Without `--ola4 on`, it requires a streaming
request and a partial response visible before the server finishes. With `--ola4 on`,
it checks the agentic runtime's visible final response without requiring partial
streaming or measuring its first token. Consult `fixtureModel` and `measurements`
in the report to distinguish the walkthroughs. Neither measures real model
inference or quality. The server closes with the runner.

`--history 10000 --python 'path/to/python'` prepares synthetic messages through
the product stores, only in a fresh, marked temporary profile. The runner requires
the backend to restore the whole dataset before testing virtualizer windows. If
the backend truncates it, the probe fails; it does not replace the workflow with
direct injection into the React store. See [project status](project-status.en.md)
for the result and current limitation.

## Isolated project and approved saves

`--project on --python 'path/to/python'` creates a synthetic project in another
temporary directory, separate from Electron's technical profile. It registers
the project through the real scope and catalog stores. The walkthrough rebuilds
the graph, selects a module, checks its impact and asks about its dependents.
“Use as context” must reach a reviewable draft without sending a turn. The
temporary project is preserved with the evidence for failure investigation.

`--save-approval on` requires `--project on` and adds a mutation probe on that QA
file: it must not change before approval; cancel must preserve bytes and draft;
approval must write the reviewed content. A backend error fails the probe and is
saved in `failureAlerts` and a screenshot. This mode does not allow editing the
repository or the user's personal documents.
The saved-file comparison uses platform line endings; before approval and after
cancellation, the original bytes are compared without normalization.

## Runtime views, attachments and missions

The following modes require `--project on`. `--runtime-views on` checks Review,
Memory, Observability and Library through their real snapshots, toggles a Skill,
verifies its state after refresh and restores activation. It also runs doctor
from Diagnostics and keeps the returned checks, including warnings; it does not
require every optional component to be installed.

`--attachments on --fixture-model on` introduces a temporary text file through
a Chromium native file drag into the composer. It traverses real preload, IPC
and staging; it does not establish acceptance of the operating-system picker.
It checks extraction, draft cancellation, persistent correction and delivery of
the corrected text to the model adapter without changing the source file.

`--mission on --fixture-model on` selects Autonomous from the UI and checks
snapshots during the turn, job/step/tree evidence and a terminal projection. It
records the actual mission outcome: a controlled response does not establish
reasoning quality or objective completion. A second mission is stopped from its
card and must end cancelled with an idle composer. With the missions already run it
opens Observability, measures by geometry (`observabilityHistory` in the report) that
neither the activity log nor the runs list has rows overlapping each other or their
heading and that no card on the screen overlaps another (intersection on both axes,
because they sit in two columns), and saves the screenshot, requiring the first run and
the first log rows to fall inside its frame: the automatic layout detector did not see
the original overlap.

`--delete on --fixture-model on --ola4 on` deletes conversations with the real
sidecar: the open one while its turn is running (the turn ends cancelled, the
private directory disappears from disk and the window lands on another
conversation), an idle open one with the confirmation word switched off in
Settings → General, and one that cannot stop in time because the fixture model
holds the request open: it must warn, delete nothing and allow a retry once the
model drops. It is a local fixture model: it does not establish behaviour with a
real model that is slow to emit its first token.

These walkthroughs add screenshots and axe audits. QA subscriptions only observe
contract events: they do not write to the store or fabricate results, approvals
or bridge events.

## Approvals, maintenance and shell

`--ola4 on --project on --fixture-model on --python 'path/to/python'` adds fixtures
persisted through the real product services before opening the app.
From the packaged window it checks:

- Inbox: approving and rejecting seeded MCP requests with risk, hash, TTL and
  written confirmation. This does not connect to or execute an external MCP server.
- Models: connection, download against the local test server, local benchmark
  and fallback order. It downloads no weights and contacts no real cloud providers.
- Memory and plugins: Dream, forgetting a pattern and enabling/disabling a plugin
  installed by the fixture through the real installer.
- Missions and worktrees: resuming and cancelling a blocked mission, and deleting
  a synthetic worktree while verifying its removal on disk.
- Maintenance: importing/removing a license signed with an ephemeral key and
  applying/reverting a signed offline update on an inactive QA runtime.
  It does not update Electron or test the remote GitHub Releases channel.
- Shell: first palette opening with immediate typing, Enter/Escape, five panels
  and width persistence after keyboard and pointer resizing.

These resources belong to the temporary profile and project; they are separate
from the user's license and installation. The operating-system ZIP picker is only
exercised with `NEXO_QA_NATIVE_PICKER=1` in an interactive session where the file is
selected. Without that option, the report keeps this limitation and only establishes
fixture installation and enabling/disabling from the UI. Other optional modes
must be requested separately; `--ola4 on` does not enable attachments, history or
every mission walkthrough.

## External MCP client

`--external-mcp on --project on --python 'path/to/python'` prepares a `.mcp.json`
in the synthetic project and a local Node stdio server in the temporary profile.
It requires no model and contacts no external services. The QA process uses this
configuration instead of inheriting the launcher's `NEXO_MCP_CONFIG`; it preserves
the runtime's risk and isolation policies.

It checks `/mcp servers` and the native Library without starting the server, and
the explicit connection from the Library with the typed confirmation of the
reviewed SHA-256. After connecting it checks discovery and the advertised tool.
Requesting a call from the Library must not execute it: the request appears in the
Inbox with its context and runs, once, only when approved there with the typed
confirmation; rejecting it and replaying a consumed or revoked approval (through
`/mcp approve`) must not execute anything. The walkthrough compares these actions
against the real process's ledger, which records only method/PID, never arguments.
Disconnecting revokes the pending request and closes the stdio child. Before
deciding the first request it saves a screenshot of the Inbox with that request
pending and the “+ 1 in the persisted queue” counter.

It closes the app with a connected server: the pending request is revoked, the
child ends and, after restarting, no authority is restored and the server does
not start on its own. It does not test untrusted code inside a sandbox. The report
and captures keep the evidence of every step.

## Isolation settings

`--isolation on --project on --python 'path/to/python'` exercises the isolation
controls in Settings → General through the packaged renderer, preload and sidecar.
It requires no model. It reads the tier reported by the runtime and changes mode
and session, comparing `isolation.changed` replies against the temporary profile's
`isolation.json`. Cancelling “Run what I approve on my machine” must preserve the
bytes; enabling it requires confirming the warning, and disabling it restores
the safe option. The walkthrough uses keyboard and pointer on real controls.

It also saves resource limits, requires the restart warning and checks that the
backend rejects invalid memory without overwriting preferences. It audits the
section with axe in both themes. It closes the app cleanly and relaunches it with
the same profile: a new native process and sidecar must recover the values and
clear the restart warning. Finally, it restores the QA profile's initial
preferences through the UI.

For this mode only, the QA process does not inherit the launcher's sandbox
environment variables, so saved preferences are loaded without overrides.
The report retains correlated events, preferences and restart process IDs.
This checks controls, validation and persistence; it does not execute untrusted
code or establish that a tier provides isolation. Use
`python scripts/smoke_sandbox.py` against the available real tier for that acceptance.

## Automated accessibility

Runs axe WCAG A/AA on Home and Appearance in both themes, Diagnostics and the
conversation. Serious or critical violations cause failure. The report also keeps
other violations and incomplete rules that require manual review. It uses axe's
official legacy mode because Electron cannot create its aggregation tab, and
requires a single frame to avoid omitting cross-origin content. This does not
establish a manual audit or acceptance of every product surface.
Before analysis, it waits for finite animations to finish, with a five-second
deadline; it records that wait and keeps every contrast rule enabled.
Home and Appearance are automatically exercised in both themes; `--isolation on`
adds isolation settings in light and dark. Other views are audited in light mode;
the width/theme/language matrix is a separate mode (`--matrix on`, below). The
script does not compare captures against visual baselines. A `passed` result may
retain incomplete rules: it does not establish complete accessibility acceptance.

The `color-contrast` rules that axe leaves incomplete (overlapped or gradient
backgrounds) are resolved with a measurement of our own: first the real background
is composited layer by layer at five points of the text and the AA threshold is
applied (4.5:1; 3:1 for large text); if a painted element sits on top or there is a
gradient, the contrast of the element's rendered pixels is measured (strongest ink
against the dominant colour). The report stores every node in
`contrastResolutions` with its method, reason, ratio and threshold. A measured
ratio below the threshold fails the run; one within 12 % of the threshold is
`borderline` and stays visible (anti-aliasing can hide the true stroke colour).
Anything that could not be measured stays `unresolved` with its reason: it is not
counted as passing.

## Visual matrix

`--matrix on --project on` (best with `--fixture-model on --ola4 on` so the screens
have data; it runs last because it changes theme, language and size) walks every
section of the navigation rail at six window widths (1366, 1280, 1024, 900, 768 and
390 px), in light and dark and in Spanish and English. For every combination it
measures horizontal overflow, runs axe (with the contrast measurement above) and
saves a `matrix-<language>-<theme>-<width>x<height>-<section>.png` capture with its
SHA-256 in the report. Horizontal overflow at 900 px or wider fails the run. The
Desktop window has a 900 px minimum by product decision, so 768 and 390 px are
emulated viewports: their layout problems are reported in
`matrix.unsupportedLayoutIssues` without failing. The captures are material for the
independent UX audit; the script does not compare them against baselines.

## Real packaged-app screenshots

Windows captures with a fresh profile, a connected engine, and no project or model.
The date, verified artifact and validation limits are recorded in
[project status](project-status.en.md). Mock visual examples used in other guides
are separate from this native walkthrough.

![Home with the dark theme](images/desktop-home-dark.png)

![Home with the light theme](images/desktop-home-light.png)

![Appearance settings](images/desktop-settings.png)

## Limits

Evidence from Windows x64 does not establish acceptance on Linux, macOS or another
architecture. Coverage depends on the options used and the package identified by
the report hashes. Having a probe does not establish that it has run on the final
candidate. Optional walkthroughs extend the coverage described above.

External MCP graphical client controls and visible tool loops, execution inside a real sandbox,
real model inference, the remote update channel, final installers, the visual and accessibility
matrix, and performance under load require their own acceptance. The report
distinguishes measurements from enforced budgets: without `--budgets`, startup
and memory thresholds are not certified.

The full repository gate is `python scripts/test_phases.py full`; this probe does
not run it. Focused checks are selected according to the change.

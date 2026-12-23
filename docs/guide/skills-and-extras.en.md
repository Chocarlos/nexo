# Skills and extras

🌐 [Español](skills-and-extras.md) · **English**

Nexo can be extended in two ways: **Skills**
(text-only working guides, no code) and **extras** (optional heavy capabilities,
installed only if you ask for them).

## Skills

To activate a Skill in the conversation with `/skill <id>` and configure tool audit and
enforcement, see [Executable Skills](../skill-runtime.en.md).

A Skill is a document (`SKILL.md` + `manifest.json`) that teaches Nexo how to
approach a kind of task. Loading it **does not run code**: Nexo only reads the
text, validates the manifest and computes a digest.

Nexo ships nine built-in Skills: repository exploration, planning,
implementation, debugging, testing, code review, security review, documentation
and release readiness.

```powershell
nexo skills list                 # catalog
nexo skills info <skill>         # details
nexo skills verify <skill>       # check integrity
nexo skills enable <skill>       # enable
nexo skills disable <skill>      # disable
nexo skills install <zip-or-folder> [--sha256 HEX]
nexo skills remove <skill>
```

The same is available with `/skills` in a conversation, in the web Console and in
the Desktop Library.

- External Skills are installed explicitly and stay **disabled** until you enable
  them.
- Each Skill declares which tools it needs. If Nexo uses another one during a
  mission, it records it for auditing (`NEXO_SKILL_TOOL_ENFORCEMENT=audit`, the
  default). Every action still goes through permissions and approvals.

How to write a Skill: [skills.en.md](../skills.en.md).

## Extras

Some capabilities need hundreds of megabytes and are not part of the core:

| Extra | What it adds | Approx. size |
|---|---|---:|
| `document-conversion` | Local conversion of legacy Office documents with LibreOffice | ~365 MB |
| `universal-extraction` | OCR, audio, scientific and multimedia formats | ~484 MB |

```powershell
nexo extras list                    # known extras and their status
nexo extras install <path.zip> [--sha256 HEX]
nexo extras verify <id>
nexo extras remove <id>
nexo extras rollback <id>
```

- The installation checks the ZIP's SHA-256 (if you provide it) and computes the
  installed content's.
- Extras may run local converters and parsers with the user's permissions; their
  own limits do not provide the agent command sandbox.
- Nexo does not download heavy binaries on its own. The bundles of these two
  extras are not published in a catalog yet: the command says so instead of
  downloading an unverified file.

More details in [extras.en.md](../extras.en.md).

## Command plugins

To add your own `/` commands there are plugins. Unlike Skills, they **do run
Python code** inside Nexo, so they are disabled and need an explicit decision. See
[plugins.en.md](../plugins.en.md).

# Declarative Skills

🌐 [Español](skills.md) · **English**

Nexo loads Skills as documents (`SKILL.md`) and `manifest.json`. Discovery only
reads text, validates the manifest and computes a digest; it does not import or
run Python, shell or scripts contained in a Skill.

The built-in Skills cover exploration, planning, implementation, debugging,
testing, code review, security, documentation and release readiness. External
Skills are installed explicitly and are disabled by default. Each Skill declares
in its manifest the tools it needs. When a mission is created those declared lists
are kept; before running each action, the runtime compares the tool with the
active lists and records `skill_tool_violation` when it does not match. The
default value of `NEXO_SKILL_TOOL_ENFORCEMENT` is `audit`: it records without
blocking. `off` disables the record. An empty list imposes no restriction. There
is no `block` mode. Execution still goes through the normal tool registry, which
keeps scopes, risk policy, approvals, redaction and evidence.

## Surfaces

```text
nexo skills list
nexo skills info <skill>
nexo skills verify <skill>
nexo skills enable <skill>
nexo skills disable <skill>
nexo skills install <zip-or-folder> [--sha256 HEX]
nexo skills remove <skill>
```

`/skills ...`, `GET /skills` and the Console's Skills panel are also available. In
the Desktop the same catalog reaches the Command Palette through `commands.list`;
that keeps the surface consistent without creating a second executor or a channel
that bypasses the bridge.

## Contract of an external Skill

```text
skill-id/
  SKILL.md
  manifest.json
  resources/       # optional, declared files only
```

The manifest declares the API version, compatibility, scopes (`workspace`,
`conversation` or `global`), tools, tool scopes, allowed modes, dependencies and
output contracts. `trust_level` only accepts `declarative` or `adapter`; an
adapter still cannot import code from the loader.

### Market Skills without manifest.json

A folder or ZIP with only a root `SKILL.md` can be installed too. Nexo reads its
leading YAML frontmatter (`name`, `description`, `version`, `tags` or `triggers`)
and builds the declarative manifest: the `name` becomes the id, and the safe
declarative files (`.md`, `.txt`, `.json`, `.yaml`, `.yml`) under `references/`,
`resources/` and `examples/` are declared as the Skill's resources. Everything
else (scripts, binaries, images) is discarded. Validation is unchanged: no path
traversal, no symbolic links, transactional publish through a hidden staging
directory. If the frontmatter carries no useful fields, the Skill is adapted with
the package name and the generic description.

### Hybrid selection and progressive reading

Built-in Skills are selected by signals in the turn objective. Workspace Skills
you enable (`nexo skills enable <id>`) become auto-selectable too: one token
match between the objective and the id or name is enough to activate them, while
loose description-only matches are not, so prompt noise cannot fire unrelated
Skills. Both share the same slots, mode filter and fallback.

When a Skill declares resources, the turn guidance includes a compact index
(`Referencias ... via read_file: skills/<id>/references/...`). The model opens
with `read_file` only the reference it needs, instead of flooding the prompt
with every file of a large Skill.

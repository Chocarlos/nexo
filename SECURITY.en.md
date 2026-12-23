# Security

🌐 [Español](SECURITY.md) · **English**

## Reporting a vulnerability

Send reports privately to [dil343766@gmail.com](mailto:dil343766@gmail.com),
with the subject “Nexo: security”. Avoid publishing exploitable details in issues,
pull requests or public comments while the problem is being assessed.

Include the version or commit, operating system, minimal reproduction steps,
observed behavior and expected impact. Use test data; remove tokens, credentials,
personal information and private repository content from logs. Do not send private
keys or complete databases.

The project maintainer will assess the report, may request additional information
and coordinate remediation and disclosure with the reporter. Security reports are
handled through this email address; no other private reporting service is assumed
to be enabled.

## Scope and versions

Nexo is preparing for its first publication. There is no stable-version maintenance
policy or general availability guarantee yet. Always identify the affected commit
or artifact so the finding can be checked. See the [project status](docs/project-status.en.md)
for current evidence and its limits.

Relevant issues include workspace boundary escapes, actions without approval,
credential exposure, unconsented cloud egress and update verification failures.
Expected behavior is described in the [security model](docs/security-model.en.md).

## Other problems

Functional bugs without sensitive information can be reported using the repository's
bug template. For conduct incidents, see the [code of conduct](CODE_OF_CONDUCT.en.md).

# Optional extras

🌐 [Español](extras.md) · **English**

Nexo keeps heavy capabilities out of the runtime's normal imports. Check
`nexo extras list` to see the known extras, their approximate size, platforms and
installation status.

| ID | Capability | Approx. size | Platforms |
| --- | --- | ---: | --- |
| `document-conversion` | Local conversion of legacy Office documents with LibreOffice | ~365 MB | Windows, macOS, Linux |
| `universal-extraction` | OCR, audio, scientific and multimedia formats | ~484 MB | Windows, macOS, Linux |

The installation validates the ZIP's SHA-256 (if one is given to the installer)
and computes the SHA-256 of the installed tree. Bundles must come from a trusted
release source and be installed with `nexo extras install <path.zip>`. The
bundles for these two IDs are not published in the built-in catalog yet; the
by-ID command says so instead of downloading an unpinned file.

The Python modules are imported from `nexo.extras` only when an integration asks
for them. Installing the bundle grants no extra access to the workspace and does
not skip Nexo's limits, timeouts or policies. No heavy binaries are downloaded
during file extraction.

To check or remove an installed bundle:

```text
nexo extras verify <id>
nexo extras remove <id>
```

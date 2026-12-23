# Desktop performance budgets

🌐 [Español](README.md) · **English**

From `desktop/`:

```sh
npm run typecheck
npx vitest run src/renderer/perf
npm run build:renderer
npm run perf
```

## Initial bundle

`scripts/perf-budget.mjs` starts from `dist/index.html`, follows scripts,
stylesheets, preloads and transitive static imports/re-exports, and deduplicates
files. It adds up each file's gzip bytes at level 6, like Vite. It excludes
dynamic chunks, fonts and sourcemaps. A missing or incomplete build produces an
error; exceeding any of the limits returns exit code 1. The default paths are
resolved relative to the script, regardless of the current directory.

Baseline measured on 2026-10-08 on `e375001`:

| Resource | Uncompressed bytes | Gzip bytes | Gzip budget | Margin over baseline |
| --- | ---: | ---: | ---: | ---: |
| Initial JS | 768504 | 236953 | 307200 (300 KiB) | 29.65 % |
| Initial CSS | 110217 | 21148 | 28672 (28 KiB) | 35.58 % |

The limits are constants in `DEFAULT_BUDGETS`; they are not recomputed from the
build under test. Only `jsdom` and `typescript`, already present in the
development dependencies, are used. The script's tests cover transitive loads,
deduplication, excluding dynamic chunks, exact limits, missing resources and the
CLI, including exit code 1 when the fixed JS and CSS budgets are exceeded. The
measurement assumes the HTML that Vite currently emits: external references, no
`<base>` and no inline JS/CSS.

## Streaming and transcript

`streamingBudget.test.tsx` hydrates the real store through `conversation.catalog`
and `conversation.history`, and adds the real turn with `turn.start` and `token`.
The fixtures contain 2000 messages and 500 token events.

- Each token is dispatched in a separate `act`: at most one render of the
  in-progress message per token (batching tokens is allowed) and zero re-renders
  of historical bubbles. The real body of `MessageBubble` is instrumented while
  keeping its `memo` boundary; the 2000 historical references must also be
  preserved.
- The reducer must process 500 tokens in under **500 ms**, taking the best of
  five passes after a warm-up. Hydration, DOM and assertions are outside the
  timing; each pass verifies the real accumulated text.
- With 2000 messages, the real virtualizer must mount **fewer than 80 rows** at
  the start, the middle and the end. It must advance its window and make the last
  message reachable. jsdom only simulates geometry: a 700 × 600 px viewport and
  120 px rows; neither ranges nor the virtualizer are mocked.

The local reference run got 0 historical re-renders, 500 live renders, 17.488 ms
in the best pass and 11/17/11 mounted rows. The 500 ms limit leaves headroom for
slow CI; jsdom measurements do not replace a native Electron profile. The
existing graph layout tests remain its coverage.

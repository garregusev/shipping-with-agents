# context-checkpoint

A Claude Code plugin that makes Claude write down what it knows before auto-compaction throws it away.

## Why

Long sessions get compacted: older turns are replaced with a summary. The summary is lossy. Exact
numbers, the decision you made an hour ago and the approach that already failed are the first things
to go. Asking Claude to "save notes before compaction" doesn't work, because nobody knows when
compaction will happen and the rule is forgotten by then.

This plugin makes it mechanical. Three hooks:

| Hook | What it does |
|---|---|
| **Stop** | Reads the real context size from the transcript. Every 100k tokens since the last checkpoint, and once just before the auto-compact window, it blocks the stop and asks Claude to run a checkpoint: write unsaved decisions, numbers, open questions and dead ends to the repo's notes, commit only those files, report in one line, stop. |
| **PreCompact** | Never blocks. Tells the summarizer to add an `UNSAVED` section listing what was not yet written to a file. |
| **SessionStart** (after compaction) | Tells Claude to save whatever the summary marked `UNSAVED`, then carry on. Resets the counter. |

Any error inside the script is logged and the hook exits quietly, so it never blocks your work.
Python 3.8+, standard library only.

## Install

Locally (Claude Code CLI or desktop):

```
/plugin marketplace add garregusev/shipping-with-agents
/plugin install context-checkpoint@shipping-with-agents
```

Cloud sessions (claude.ai/code) do not read `~/.claude`, and a repo's `extraKnownMarketplaces` is not
added there. They get plugins from your claude.ai account: open
[claude.ai/customize/plugins](https://claude.ai/customize/plugins), add the marketplace
`garregusev/shipping-with-agents`, and enable `context-checkpoint`.
See [cloud environments](https://code.claude.com/docs/en/cloud-environments).

## Push policy

- **Local:** the checkpoint commits, never pushes. You decide when to push.
- **Cloud** (`CLAUDE_CODE_REMOTE=true`): the machine is thrown away when the session ends, so an
  unpushed commit is lost. The script adds a rule: push the commit to the current branch if it is not
  the repo's default branch. Never push to the default branch.

## Settings

All optional, read from the environment.

| Variable | Default | Meaning |
|---|---|---|
| `CHECKPOINT_STEP_TOKENS` | `100000` | Checkpoint every this many tokens of context growth. |
| `CHECKPOINT_MARGIN_TOKENS` | `50000` | One extra checkpoint at (window − margin). |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | `400000` (script default) | The window the script assumes. Accepts `400000`, `400k`, `1m`. |
| `CHECKPOINT_STATE_DIR` | `~/.claude/state/context-checkpoint` | Per-session state and `log.jsonl`. |
| `CHECKPOINT_PROMPT_FILE` | unset | Use this file as the checkpoint prompt. |

The 400k default matches models with a native 1M window, which compact near 400K by default (about
367K) — see [default auto-compact thresholds](https://code.claude.com/docs/en/model-config#default-auto-compact-thresholds).
On a smaller window, set `CLAUDE_CODE_AUTO_COMPACT_WINDOW` yourself. A plugin cannot set Claude Code's
own environment variables, so the script can only read it; set it in your shell or in the `env` block
of your settings.

## Your own prompt

The bundled prompt is [`scripts/checkpoint_prompt.md`](scripts/checkpoint_prompt.md). To replace it,
either set `CHECKPOINT_PROMPT_FILE`, or create `~/.claude/context-checkpoint/prompt.md` — if that file
exists, it is used instead. Keep the numbered steps if you keep them at all: the after-compaction
message refers to "step 6" (stop where you were). In cloud sessions the push rule is appended to
whichever prompt is used.

## Calibration

STEP and MARGIN are guesses. Every hook call appends one line to
`~/.claude/state/context-checkpoint/log.jsonl`: the action (`allow`, `block`, `checkpoint_done`,
`after_compact`, `error`), the real context size, the window, and the trigger for PreCompact. Stop and
SessionStart also record local git facts (branch, unpushed commit count) so you can see how often work
sits unpushed. The log stays on your machine; nothing is sent anywhere.

Useful questions for the log after a couple of weeks: how often did `precompact` fire without a
`block` shortly before it (margin too small)? How many checkpoints reported nothing to save (step too
small)?

## Known limits

- **Context is measured after the last turn**, from the transcript. A single huge turn can jump past
  the margin and hit compaction before the Stop hook gets a chance.
- **Idle compaction.** Interactive sessions with context ≥200k can compact after about an hour idle
  ([idleCompaction](https://code.claude.com/docs/en/settings-reference#idlecompaction)). That fires
  PreCompact with trigger `auto` but no new Stop, so only the `UNSAVED` summary + SessionStart path covers
  it.
- **PreCompact never blocks.** Blocking it can fail a request that already hit the limit, so it only
  shapes the summary (its stdout becomes summary instructions; keep them under 10k characters).
- **The window is a guess** unless you set `CLAUDE_CODE_AUTO_COMPACT_WINDOW`.
- **Another Stop hook** can also set `stop_hook_active`. The script only credits a checkpoint after its
  own block (a `pending` flag), so it neither loops nor skips.

Hook contract details (Stop `decision: block`, `stop_hook_active`, PreCompact stdout, SessionStart
`source: compact` and `additionalContext`): [hooks reference](https://code.claude.com/docs/en/hooks).
Plugin layout and `${CLAUDE_PLUGIN_ROOT}`: [plugins reference](https://code.claude.com/docs/en/plugins-reference).

## Tests

```
python3 plugins/context-checkpoint/tests/test_checkpoint.py
```

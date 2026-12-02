#!/usr/bin/env python3
"""Save session knowledge to git before auto-compaction loses it, with no manual step.

Modes (argv[1]), each wired as a Claude Code hook in ../hooks/hooks.json:
  stop          Stop hook. Reads the real context size from the transcript; at every
                CHECKPOINT_STEP_TOKENS since the last checkpoint, and once at
                (auto-compact window - CHECKPOINT_MARGIN_TOKENS), blocks the stop so the
                model runs the checkpoint before handing the turn back.
  precompact    PreCompact hook. Never blocks (blocking can fail a request that hit the
                context limit); its stdout becomes instructions for the summary.
  sessionstart  SessionStart hook. After a compaction, tells the model to write down what
                the summary marked UNSAVED, and resets the checkpoint baseline.

Fail-safe: any error is logged and the hook exits 0 without output, so it never blocks work.
Python 3.8+, standard library only. Nothing is sent anywhere; the log stays in STATE_DIR.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.expanduser(
    os.environ.get("CHECKPOINT_STATE_DIR", "~/.claude/state/context-checkpoint"))
USER_PROMPT_FILE = "~/.claude/context-checkpoint/prompt.md"

# Explicit guesses, env-configurable; every decision is logged with the actual context size
# to log.jsonl so they can be calibrated.
DEFAULT_WINDOW = 400_000
STEP = int(os.environ.get("CHECKPOINT_STEP_TOKENS", "100000"))
MARGIN = int(os.environ.get("CHECKPOINT_MARGIN_TOKENS", "50000"))

SUMMARY_INSTRUCTIONS = """In the summary, add a section titled UNSAVED. List verbatim every decision
the user made, number (with its source), finding, open question and deferred idea from the conversation
since the last CHECKPOINT that the session has not yet written to a file or committed. Keep exact
figures, ticket keys with titles, and names; do not paraphrase them. If everything was saved, write
"UNSAVED: none"."""

AFTER_COMPACT = """The conversation was just compacted. Before anything else, if the summary's UNSAVED
section lists items, run the checkpoint below for exactly those items, then continue the task you were
on (here step 6 does not apply, and the one-line report needs no repeated question).

"""

CLOUD_PUSH = """

Cloud session: this machine is discarded when the session ends, so a commit that is not pushed is lost.
This overrides "do not push": after committing, push the commit to the current branch if it is not the
repository's default branch. Never push to the default branch; if you are on it, leave the commit
unpushed and say so in the one-line report."""


def parse_tokens(value):
    v = str(value).strip().lower()
    mult = 1
    if v.endswith("k"):
        mult, v = 1_000, v[:-1]
    elif v.endswith("m"):
        mult, v = 1_000_000, v[:-1]
    return int(float(v) * mult)


def window():
    raw = os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
    try:
        return parse_tokens(raw) if raw else DEFAULT_WINDOW
    except ValueError:
        return DEFAULT_WINDOW


def is_cloud():
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true"


def context_size(transcript_path):
    """Context of the last main-chain assistant turn: all input tokens the API counted."""
    last = None
    try:
        with open(os.path.expanduser(transcript_path)) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("type") != "assistant" or rec.get("isSidechain"):
                    continue
                u = (rec.get("message") or {}).get("usage")
                if not u:
                    continue
                last = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                        + u.get("cache_read_input_tokens", 0))
    except OSError:
        return None
    return last


def state_path(session_id):
    return os.path.join(STATE_DIR, "%s.json" % session_id)


def load_state(session_id):
    try:
        with open(state_path(session_id)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"last_checkpoint": 0}


def save_state(session_id, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = state_path(session_id) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, state_path(session_id))


def log(**rec):
    os.makedirs(STATE_DIR, exist_ok=True)
    rec["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(os.path.join(STATE_DIR, "log.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")


def git_state(cwd):
    """Local log only: is there committed work that is not on the remote yet."""
    import subprocess

    def git(*args):
        r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=3)
        return r.stdout.strip() if r.returncode == 0 else None

    if not cwd or git("rev-parse", "--is-inside-work-tree") != "true":
        return {"repo": None}
    top = git("rev-parse", "--show-toplevel")
    st = {"repo": os.path.basename(top or ""), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
          "has_remote": bool(git("remote")), "upstream": git("rev-parse", "--abbrev-ref", "@{u}")}
    if st["upstream"]:
        st["unpushed"] = int(git("rev-list", "--count", "@{u}..HEAD") or 0)
        oldest = git("log", "--format=%ct", "--reverse", "@{u}..HEAD")
    else:
        # no upstream: count commits that are on no remote branch at all
        st["unpushed"] = int(git("rev-list", "--count", "HEAD", "--not", "--remotes") or 0)
        oldest = git("log", "--format=%ct", "--reverse", "HEAD", "--not", "--remotes")
    if oldest:
        st["oldest_unpushed_h"] = round((time.time() - int(oldest.split()[0])) / 3600, 1)
    return st


def safe_git_state(cwd):
    try:
        return git_state(cwd)
    except Exception as e:  # tracking must never break the hook
        return {"error": repr(e)}


def prompt_file():
    """CHECKPOINT_PROMPT_FILE, else the user's override file if it exists, else the bundled prompt."""
    env = os.environ.get("CHECKPOINT_PROMPT_FILE")
    if env:
        return os.path.expanduser(env)
    user = os.path.expanduser(USER_PROMPT_FILE)
    if os.path.isfile(user):
        return user
    return os.path.join(HERE, "checkpoint_prompt.md")


def checkpoint_prompt():
    with open(prompt_file()) as f:
        text = f.read().rstrip("\n")
    if is_cloud():
        text += CLOUD_PUSH
    return text + "\n"


def on_stop(payload):
    sid = payload.get("session_id", "unknown")
    ctx = context_size(payload.get("transcript_path", ""))
    win = window()
    state = load_state(sid)
    last = state.get("last_checkpoint", 0)

    if ctx is None:
        log(mode="stop", session=sid, action="skip_no_transcript", window=win)
        return None
    if ctx < last:  # context shrank: a compaction happened since the last checkpoint
        last = 0
    if payload.get("stop_hook_active") and state.get("pending"):
        # We are in the continuation our own block started: the checkpoint ran. Never loop.
        # (stop_hook_active alone is not enough: another Stop hook may have blocked.)
        state["last_checkpoint"] = ctx
        state["pending"] = False
        save_state(sid, state)
        log(mode="stop", session=sid, action="checkpoint_done", ctx=ctx, window=win,
            git=safe_git_state(payload.get("cwd")))
        return None

    pre_mark = win - MARGIN
    due_step = ctx - last >= STEP
    due_pre = ctx >= pre_mark and last < pre_mark
    state["last_checkpoint"] = last
    save_state(sid, state)
    if not (due_step or due_pre):
        log(mode="stop", session=sid, action="allow", ctx=ctx, last=last, window=win)
        return None
    state["pending"] = True
    save_state(sid, state)
    log(mode="stop", session=sid, action="block", ctx=ctx, last=last, window=win,
        reason="pre_threshold" if due_pre and not due_step else "step")
    return {"decision": "block",
            "reason": "Context is at %dk tokens (auto-compact at %dk).\n\n%s"
                      % (ctx // 1000, win // 1000, checkpoint_prompt())}


def on_precompact(payload):
    log(mode="precompact", session=payload.get("session_id"), trigger=payload.get("trigger"),
        ctx=context_size(payload.get("transcript_path", "")), window=window())
    return SUMMARY_INSTRUCTIONS


def on_sessionstart(payload):
    if payload.get("source") != "compact":
        # what was left unpushed when a session starts on this repo (local log only)
        log(mode="sessionstart", session=payload.get("session_id"), source=payload.get("source"),
            git=safe_git_state(payload.get("cwd")))
        return None
    sid = payload.get("session_id", "unknown")
    state = load_state(sid)
    state["last_checkpoint"] = 0
    state["pending"] = False
    save_state(sid, state)
    log(mode="sessionstart", session=sid, action="after_compact")
    return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                   "additionalContext": AFTER_COMPACT + checkpoint_prompt()}}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        out = {"stop": on_stop, "precompact": on_precompact,
               "sessionstart": on_sessionstart}[mode](payload)
    except Exception as e:  # fail-safe: never break the session
        try:
            log(mode=mode, action="error", error=repr(e))
        except Exception:
            pass
        return 0
    if out is None:
        return 0
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

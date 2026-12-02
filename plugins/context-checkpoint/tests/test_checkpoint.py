#!/usr/bin/env python3
"""Tests for scripts/checkpoint.py. Standard library only: python3 tests/test_checkpoint.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "checkpoint.py")


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        self.transcript = os.path.join(self.dir, "transcript.jsonl")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CHECKPOINT_", "CLAUDE_CODE_"))}
        self.env.update(HOME=self.home, CHECKPOINT_STATE_DIR=os.path.join(self.dir, "state"))

    def tearDown(self):
        self.tmp.cleanup()

    def set_context(self, tokens):
        """Fake transcript whose last main-chain assistant turn used `tokens` of context."""
        recs = [
            {"type": "user", "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "message": {"usage": {"input_tokens": 5}}},
            # sidechain (subagent) turns must be ignored
            {"type": "assistant", "isSidechain": True,
             "message": {"usage": {"input_tokens": 999_999}}},
            {"type": "assistant", "message": {"usage": {
                "input_tokens": 1000, "cache_creation_input_tokens": 2000,
                "cache_read_input_tokens": tokens - 3000}}},
        ]
        with open(self.transcript, "w") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
            f.write("not json\n")

    def run_hook(self, mode, payload=None, raw=None, **env):
        e = dict(self.env, **env)
        stdin = raw if raw is not None else json.dumps(payload or {})
        r = subprocess.run([sys.executable, SCRIPT, mode], input=stdin, capture_output=True,
                           text=True, env=e, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def stop(self, tokens, active=False, **env):
        self.set_context(tokens)
        out = self.run_hook("stop", {"session_id": "s1", "transcript_path": self.transcript,
                                     "stop_hook_active": active, "cwd": self.dir}, **env)
        return json.loads(out) if out else None

    def log(self):
        with open(os.path.join(self.dir, "state", "log.jsonl")) as f:
            return [json.loads(line) for line in f]

    # --- stop -------------------------------------------------------------------------------

    def test_no_block_below_step(self):
        self.assertIsNone(self.stop(99_000))

    def test_block_at_step(self):
        out = self.stop(100_000)
        self.assertEqual(out["decision"], "block")
        self.assertIn("Context is at 100k tokens (auto-compact at 400k)", out["reason"])
        self.assertIn("CHECKPOINT", out["reason"])
        self.assertIn("Do not push.", out["reason"])
        self.assertNotIn("Cloud session", out["reason"])

    def test_checkpoint_done_then_no_loop(self):
        self.assertEqual(self.stop(120_000)["decision"], "block")
        self.assertIsNone(self.stop(125_000, active=True))  # our continuation: credited
        self.assertEqual(self.log()[-1]["action"], "checkpoint_done")
        self.assertIsNone(self.stop(126_000, active=True))  # repeat: no loop
        self.assertIsNone(self.stop(200_000))                # < last + STEP
        self.assertEqual(self.stop(225_000)["decision"], "block")

    def test_other_hooks_stop_active_is_not_credited(self):
        # another Stop hook blocked (stop_hook_active) without our block pending
        out = self.stop(150_000, active=True)
        self.assertEqual(out["decision"], "block")
        self.assertNotIn("checkpoint_done", [r.get("action") for r in self.log()])
        self.assertIsNone(self.stop(152_000, active=True))
        self.assertEqual(self.log()[-1]["action"], "checkpoint_done")

    def test_pre_threshold_block_once(self):
        self.stop(300_000)
        self.stop(301_000, active=True)                      # checkpoint at 301k
        out = self.stop(355_000)                             # >= 400k - 50k, step not due
        self.assertEqual(out["decision"], "block")
        self.assertEqual(self.log()[-1]["reason"], "pre_threshold")
        self.stop(356_000, active=True)
        self.assertIsNone(self.stop(370_000))                # only once

    def test_window_env(self):
        self.assertEqual(self.stop(160_000, CLAUDE_CODE_AUTO_COMPACT_WINDOW="200k",
                                  CHECKPOINT_STEP_TOKENS="500000")["decision"], "block")

    def test_reset_after_shrink(self):
        self.stop(200_000)
        self.stop(210_000, active=True)                      # last = 210k
        self.assertIsNone(self.stop(50_000))                 # shrank: baseline 0, 50k < step
        self.assertEqual(self.stop(110_000)["decision"], "block")

    def test_missing_transcript(self):
        out = self.run_hook("stop", {"session_id": "s1", "transcript_path": "/nonexistent"})
        self.assertEqual(out, "")

    # --- precompact / sessionstart ------------------------------------------------------------

    def test_precompact_prints_instructions(self):
        self.set_context(390_000)
        out = self.run_hook("precompact", {"session_id": "s1", "trigger": "auto",
                                           "transcript_path": self.transcript})
        self.assertIn("UNSAVED", out)
        self.assertLess(len(out), 10_000)

    def test_sessionstart_compact(self):
        self.stop(200_000)
        out = json.loads(self.run_hook("sessionstart", {"session_id": "s1", "source": "compact"}))
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "SessionStart")
        self.assertIn("just compacted", hso["additionalContext"])
        self.assertIn("CHECKPOINT", hso["additionalContext"])
        with open(os.path.join(self.dir, "state", "s1.json")) as f:
            self.assertEqual(json.load(f)["last_checkpoint"], 0)

    def test_sessionstart_other_sources_silent(self):
        for source in ("startup", "resume", "clear"):
            self.assertEqual(self.run_hook("sessionstart", {"session_id": "s1", "source": source,
                                                            "cwd": self.dir}), "")

    # --- fail-safe ----------------------------------------------------------------------------

    def test_garbage_stdin(self):
        for mode in ("stop", "precompact", "sessionstart", "bogus"):
            for raw in ("{{not json", "[1, 2]", "\x00\xff"):
                self.assertEqual(self.run_hook(mode, raw=raw), "")

    # --- prompt override and cloud ------------------------------------------------------------

    def test_override_env_file(self):
        p = os.path.join(self.dir, "mine.md")
        with open(p, "w") as f:
            f.write("MY OWN CHECKPOINT\n")
        out = self.stop(100_000, CHECKPOINT_PROMPT_FILE=p)
        self.assertIn("MY OWN CHECKPOINT", out["reason"])
        self.assertNotIn("Do not push.", out["reason"])

    def test_override_user_file(self):
        d = os.path.join(self.home, ".claude", "context-checkpoint")
        os.makedirs(d)
        with open(os.path.join(d, "prompt.md"), "w") as f:
            f.write("USER FILE CHECKPOINT\n")
        self.assertIn("USER FILE CHECKPOINT", self.stop(100_000)["reason"])

    def test_cloud_adds_push_rule(self):
        out = self.stop(100_000, CLAUDE_CODE_REMOTE="true")
        self.assertIn("Cloud session", out["reason"])
        self.assertIn("Never push to the default branch", out["reason"])
        ctx = json.loads(self.run_hook("sessionstart", {"session_id": "s1", "source": "compact"},
                                       CLAUDE_CODE_REMOTE="true"))
        self.assertIn("Never push to the default branch",
                      ctx["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

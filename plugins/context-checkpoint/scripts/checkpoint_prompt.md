CHECKPOINT (automatic, from the context-checkpoint hook; the user does not run it by hand).

The session context is growing toward auto-compaction, which replaces older turns with a lossy summary.
Before continuing, save what exists only in this conversation:

1. Look through the conversation since the last checkpoint for decisions the user made, findings,
   numbers with their source, open questions, deferred ideas, and dead ends worth not repeating.
2. Compare them with what is already written down. Write only what is missing: in a project repo, to
   its own notes (for example docs/handover/main.md, docs/issues/backlog.md, CLAUDE.md for standing
   rules); outside a project, to ~/claude-notes/notes.md (create it if missing).
3. If the files you changed are in a git repo, commit only those files (name them in `git commit`;
   never `git add -A`, never someone else's staged changes). Do not push.
4. Do not post anything on shared platforms (issue trackers, wikis, chat, GitHub comments).
5. This is a service turn: report in one line which files you updated, or
   `checkpoint: nothing new to save`. If the turn ended with a question to the user, repeat that
   question after the one-line report, so it stays the last thing the user sees.
6. Then stop where you were about to stop. Do not start new work.

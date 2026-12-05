# FAQ & Troubleshooting

- **Anchor check failed (`quote similarity < 0.8` or out of range)**: Re-read the exact line numbers in the target file and quote a contiguous <=200-char snippet verbatim.
- **Manifest `consistency.stale-cmd-deps` or `consistency.unverified-cmd` in `qsf eval`**: Re-run `qsf verify` after script/config changes, or ensure commands in `SKILL.md` / `commands.md` match exact `(cwd, env_vars, cmd)` entries in `manifest.json` (or mark unverified commands with `(unverified)`).
- **Large repositories**: Submit batches per module with `qsf submit model:<batch> <file> --append`.
- **Clean clone missing `.qsf/`**: Run `qsf refresh` — Path B automatically extracts historical IDs, `<!-- qsf:human -->` blocks, and existing `test-bindings.json` from `.agents/skills/<name>/` and guides a state-preserving rebuild.
- **Dirty working tree during `init` / `verify`**: Allowed, with snapshot bound to exact `(commit, dirty=true, tree_sha)`. Worktree isolation automatically syncs tracked diff + untracked files before running commands.

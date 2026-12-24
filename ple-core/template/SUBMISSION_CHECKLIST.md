# Final submission checklist (owner: P1, with P5)

Commands for each step: `ple-core/docs/FINAL_RUN.md` in the shared repo.

- [ ] `ple_core/` refreshed from ple-core v1.0 (`python ../ple-core/scripts/sync_core.py .`)
- [ ] `submission.yaml` names one of the 11 `google-cloud/<id>` models
- [ ] If another model made `artifacts/`, the writeup names it; its key had training and data sharing turned off
- [ ] `uv run python -m kit check <this repo>` passes every stage with the model that makes the artifacts, and `kit validate` passes with the submitted one
- [ ] Dev run: `uv run python eval/run.py <this repo>` wrote `artifacts/` (never edited by hand); tasks we could not run are listed in the writeup
- [ ] `uv run python -m kit artifacts <this repo>` passes; artifacts/ < 512 MiB and < 10,000 files
- [ ] `git add -A && git commit`; record the 40-character SHA: `git rev-parse HEAD`
- [ ] Repo pushed to GitHub, with the ple-submission GitHub App installed while it is private
- [ ] Writeup ≤ 2,000 words, cover image + 3 figures, repo link + SHA at the top, judge model named
- [ ] Writeup **submitted** on Kaggle (not just saved as a draft)
- [ ] Repo made **public** right after the deadline (6 Jan 2027, 5:29 AM IST)
- [ ] Writeup link sent to Prof. Kumar

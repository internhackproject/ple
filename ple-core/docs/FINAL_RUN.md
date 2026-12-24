# From code freeze to a submitted entry (owner: P1)

Both teams follow these steps, each in its **own** submission repo. Team A's is `BlackCoffeeCode/ple-team-a` (private). Kaggle closes on **6 Jan 2027, 5:29 AM IST**; aim to submit on 4 Jan.

Based on the competition's Overview page and the organizers' [FAQ](https://www.kaggle.com/competitions/physical-engineerings-last-exam/discussion/771070) (read on 24 Dec 2026). Check both again before submitting.

## 1. Choose the model that makes the artifacts

It may be cheaper than the model we submit with, and doesn't have to be one of the 11 sponsored ones. No Google Cloud billing is needed. Two rules:

- A personal API key must have **training and data sharing turned off**. The free tier of Google AI Studio has no such switch, so **don't use a free AI Studio key for dev tasks**.
- The writeup must name this model and the judge.

What fits: a paid key with training off, or an open-weight model we host. Not allowed: Kaggle's model quota, or a model served from a Kaggle notebook.

## 2. Freeze and copy (1 Jan)

```bash
git switch main && git pull                                        # in the shared repo
python ple-core/scripts/sync_core.py ple-team-a                    # commit if this changes anything
python ple-core/scripts/check_entry.py ple-team-a --mock           # must pass every stage
git clone https://github.com/BlackCoffeeCode/ple-team-a.git ../ple-team-a
python ple-core/scripts/publish_entry.py ple-team-a ../ple-team-a  # then commit in ../ple-team-a
```

**Don't create a private submission repo inside the `internhackproject` organization.** All 10 members can read every repo there, so the other team would see it, and the rules ban sharing code privately between teams. Use a personal account and add only your own team.

Set the **target** model in the shared repo's `ple-team-a/submission.yaml` before copying.

## 3. Run the dev tasks (1–3 Jan)

Copy the submission repo from your machine to the VM ([AZURE_VM.md](AZURE_VM.md)). This way the VM needs no GitHub sign-in:

```bash
rsync -az -e "ssh -i ~/.ssh/ple_azure" ../ple-team-a/ azureuser@<ip>:ple-team-a/
```

Then on the VM:

```bash
cd ~/ple
sed -i 's#^model_api:.*#model_api: <model from step 1>#' ~/ple-team-a/submission.yaml
uv run python -m kit check ~/ple-team-a --env-file ~/ple-local.env --cancel-test
nohup python3 ple-core/scripts/vm_run.py --max-hours 20 -- \
  uv run python eval/run.py ~/ple-team-a --env-file ~/ple-local.env --trials 1 > ~/final.log 2>&1 &
```

- This writes `artifacts/`. **Never edit it by hand and never add placeholder files.**
- `--tasks a,b,c` runs only some tasks and leaves the others' artifacts as they are, so the run can be split over several days. Start with the 17 tasks that don't use the project apps.
- A missing task scores 0 but doesn't disqualify us. The 12 app-based rubric tasks need up to 12 GB plus our harness, so some may not fit on a 16 GB VM: leave those out and say so in the writeup.
- Set `JUDGE_BASE_URL`, `JUDGE_API_KEY` and `JUDGE_MODEL` in `~/ple-local.env` to choose the judge. The organizers re-score with their own.

## 4. Switch to the target model and commit (3–4 Jan)

Start the VM again, then on your machine, in the shared repo. Only `artifacts/` comes back, so `submission.yaml` here still names the target model:

```bash
rsync -az --delete -e "ssh -i ~/.ssh/ple_azure" azureuser@<ip>:ple-team-a/artifacts/ ../ple-team-a/artifacts/
uv run python -m kit validate ../ple-team-a && uv run python -m kit artifacts ../ple-team-a
cd ../ple-team-a && git add -A && git commit -m "PLE harness submission" && git push
git rev-parse HEAD                                         # the 40-character SHA for the writeup
```

A warning about the switched model is expected and doesn't disqualify us. If the harness changes after this, run `publish_entry.py` and the kit checks again, and note in the writeup which commit made the artifacts.

## 5. Submit on Kaggle (4 Jan)

- Install the **ple-submission GitHub App** on the submission repo, because it is private. The repo's owner must do this.
- Writeup: at most 2,000 words, a cover image, 3 figures, the SHA at the top, and the repo under Project Links.
- Click **Submit**: a draft isn't judged.
- After the deadline (from 6 Jan, 5:30 AM IST), make the repo **public**.
- Send the writeup link to Prof. Kumar.

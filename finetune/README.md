# WP9 fine-tuning: how to run it

Two ways to run `kaggle_train.ipynb` on a free Kaggle T4. Both read D1 from the repository (`data/d1/`), so no upload is needed. The repository is public, so no GitHub token is needed either.

## A. In the browser (no setup)

1. kaggle.com, Create, New Notebook, File, Import Notebook, upload `finetune/kaggle_train.ipynb`.
2. Settings on the right: Accelerator GPU T4 x1, Internet On.
3. In the first code cell set `BRANCH` to `main`.
4. Run All. One run (3 epochs over 1,407 records) took 1.97 GPU-hours on a Kaggle T4 on 24 Nov (about $0.69 at $0.35/h) and 1.4 hours on an RTX 3080; the sweep and the learning curve are four runs each.
5. When it finishes, download `/kaggle/working/routechatbot_adapter.zip` from the Output panel, and note the GPU hours and cost printed by the last cell.

## B. From the command line (Kaggle API)

1. kaggle.com, Settings, API, Create New Token. Save the downloaded `kaggle.json` to `~/.kaggle/kaggle.json` on a Mac or Linux, or `C:\Users\<you>\.kaggle\kaggle.json` on Windows.
2. Put your Kaggle username in `finetune/kernel-metadata.json` in place of `KAGGLE_USERNAME`.
3. From the repository root:

```bash
cd finetune
kaggle kernels push -p .            # uploads and starts the notebook on a T4
kaggle kernels status <username>/routechatbot-wp9-fine-tune
kaggle kernels output <username>/routechatbot-wp9-fine-tune -p artifacts/kaggle_output   # when complete
```

The adapter zip lands in `artifacts/kaggle_output/`. Unzip it to `finetune/artifacts/adapter/` (git-ignored) or set `CLASSIFIER_ADAPTER_DIR`, and `CLASSIFIER_BACKEND=ft` works.

## After training

- Share the adapter zip as a private Kaggle dataset so the team can run the `ft` backend.
- `finetune/artifacts/<run>/run.json` holds GPU hours and cost for WP11; `select_results.json` holds the validation scores.
- The four-backend comparison on the frozen test set is WP10's `uv run python -m eval.run_eval --classifier`, with `CLASSIFIER_ADAPTER_DIR` set and an API key in `.env` for the two prompted backends.

## Learning curve and sweep (steps 5 and 6)

The learning curve was run on 26 Nov with the deployed recipe (guide v2, bf16, max_length 2048) on the first 200, 400 and 800 records of the seed-42 shuffle; the 1,407-record point is the deployed run. Validation joint exact match of the selected checkpoint (`finetune/learning_curve.json`):

| Training records | Best checkpoint | Validation joint exact match | GPU-hours (RTX 3080) |
|---|---|---|---|
| 200 | checkpoint-75 | 0.528 | 0.20 |
| 400 | checkpoint-100 | 0.623 | 0.38 |
| 800 | checkpoint-200 | 0.724 | 0.73 |
| 1,407 | final | 0.729 | 1.41 |

About 800 labelled records give nearly all of the value. The hyper-parameter sweep (step 5) was not run: one setting per guide version, reported as a limitation; the notebook keeps it behind `RUN_SWEEP`. Classifier latency on the demo hardware is in `finetune/latency_bench_24nov.json` (`scripts/classifier_latency_bench.py`); the Apple GPU row is not measured because the team has no Apple-silicon Mac.

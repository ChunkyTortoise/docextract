# Project page (static preview, `site/`)

Open [replay.html](replay.html) directly from a checkout. The browser reads local data and needs no server, key or build step. Select any bar to compare the original input with the expected and extracted fields.

The Python scorer runs twice, once with stored predictions and once with `total` and `total_amount` removed. After changing the scorer or fixtures, preview the new data with `python3 -m scripts.build_replay_demo` from the repo root. The generated output belongs in `site/replay-data.js`. Verify it with `python3 -m pytest tests/unit/test_replay_demo.py`.

## Serve locally

From the repo root:

```bash
python -m http.server 4173 --bind 127.0.0.1 --directory site
```

Open http://127.0.0.1:4173 and choose **Simulate a regression**. The replay opens at 0.9555. Choose **Simulate missing totals** to see 0.8624 and a failed gate. Use **Overview** to return. Keep all assets together so relative URLs work under a project subdirectory.

## Alternatives

Any static file server works, for example:

```bash
npx --yes serve site -p 4173
```

## Deploy

Upload the `site/` directory to any static host (GitHub Pages, Cloudflare Pages, S3 + CloudFront, etc.). No compile step.

## Content sources

Copy and metrics on the page mirror the README and `docs/portfolio-metrics.yaml`. Update those sources first, then refresh `site/index.html` if numbers or links change.

The hero proof image is `site/eval-proof.svg`, kept in lockstep with `docs/assets/eval-proof.svg`. The 1280×640 social card lives at `docs/assets/social-preview.svg`; it has not been uploaded to GitHub Settings.

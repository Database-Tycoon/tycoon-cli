<!-- Thanks for contributing to tycoon-cli! Keep this short — a rough description is plenty. -->

## What this does

<!-- One or two sentences. What changes, and why. -->

## Mental model

<!-- How a reviewer should picture the change. Skip for one-line fixes. -->

- Input: what the code receives (config, data, events, a user action).
- Change: what this PR does differently with it.
- Outcome: what the user or the next stage sees now, and what they saw before.

## Linked issue

<!-- gh-N, as in the title. Closing keywords don't fire on merges into a release branch, so the issue is closed by hand after the merge. -->

#

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Docs
- [ ] Refactor / internal
- [ ] Other:

## Checklist

- [ ] `pre-commit run --all-files` passes
- [ ] Tests pass locally, and the offline `csv-import` pipeline still runs end to end (this is the CI gate — if it breaks, the release is blocked)
- [ ] Added or updated tests where it made sense
- [ ] Added a `changelog.d/` entry if this is user-facing
- [ ] Updated docs / README if behavior or commands changed

## Notes for reviewers

<!-- Anything worth calling out: tradeoffs, things you're unsure about, follow-ups. Optional. -->

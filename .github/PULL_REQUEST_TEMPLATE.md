## Summary

Briefly describe what this PR changes and why.

## Related Issue

Closes #

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation update
- [ ] Refactor / cleanup
- [ ] CI / Docker / tooling

## Checklist

- [ ] No secrets, `.env`, `.capture/`, cookies, or API keys are included in this diff
- [ ] Relevant checks pass locally:
  - [ ] `uv run ruff check src scripts tests`
  - [ ] `uv run pytest -v`
  - [ ] `node --check worker/src/index.js && node --test worker/test/index.test.js`
  - [ ] `cd mobile && npm run typecheck`
- [ ] New/updated unit tests remain offline (mocked HTTP)
- [ ] Documentation updated if behavior or env vars changed

This is personal development. The generic terms map to these tools:

- **Change request:** a GitHub pull request. A pushed branch or a draft PR is visible to others, so the draft is
  the committed task branch in the worktree; on the person's Publish answer the worker pushes it
  (`git push -u origin <branch>`) and opens the PR (`gh pr create`), or readies one (`gh pr ready <n>`).
- **CI checks:** the repository's GitHub Actions. **Required approval:** branch protection review.
- **Release pipeline:** the repository's deploy workflow.
- **Tests:** the repository's own test runner, filtered to the changed files while working, then the full suite before the pull request.

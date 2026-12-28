# Publishing the Docs

`.github/workflows/deploy-docs.yml` runs on pushes to `main` that touch `docs/**`
or `mkdocs.yml`. It calls reusable-workflows' `docs-deploy.yml` with
`deploy-target: artifact`. That builds with `uv run --frozen mkdocs build
--strict`. So when an internal link breaks, or a nav entry names a deleted file,
the build fails rather than publishing a hole. The workflow then uploads the
built site as the `site` artifact. `workflow_dispatch` rebuilds without a docs
change.

The docs host pulls that artifact from the run, so nothing publishes to GitHub
Pages and nothing publishes from a desk. The host finds the run by the
workflow's path. Renaming or moving the file stops publishing without failing
anything.

`site_url` in `mkdocs.yml` is the host's address for this site. The sitemap and
each page's canonical link are built from it.

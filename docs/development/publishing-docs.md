# Publishing the Docs

`.github/workflows/deploy-docs.yml` runs on pushes to `main` that touch `docs/**`,
`mkdocs.yml` or the workflow itself. It calls reusable-workflows'
`static-site-release.yml`, which builds with `uv run --frozen mkdocs build
--strict`. So when an internal link breaks, or a nav entry names a deleted file,
the build fails rather than publishing a hole. `workflow_dispatch` releases
without a docs change.

The release indexes the built site with Pagefind and packs it into a Caddy image
that serves it under `/dotfiles/`. It pushes the image and the manifests that
deploy it to `ghcr.io/datapointchris/dotfiles/docs`. The workflow's `sign` job
then signs the manifests keylessly as `deploy-docs.yml` on `main`. The docs host
follows those manifests by version, and applies only a version that this
signature covers. The shared workflow signs too, but as the shared file, which a
run on any branch of any caller can claim. Nothing publishes to GitHub Pages,
and nothing publishes from a desk.

Each release's version is `1.<first-parent commits on main>.0`, and the release
tags its commit `docs/v<version>`. The `docs/` prefix keeps those tags apart from
the `v` tags that this repo's own release cuts.

`site_url` in `mkdocs.yml` is the host's address for this site. The sitemap and
each page's canonical link are built from it.

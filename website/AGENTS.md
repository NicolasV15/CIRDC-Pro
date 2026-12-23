# Siftra website contract

## Source and development

This is the website package in the parent Siftra (formerly CIRDC-Pro) repository. Frontend source
is in `web/`; website APIs are in `src/siftra/web/`. Git operations belong to the
parent repository. Read `../docs/LOCAL_REMOTE_WORKFLOW.md` for shared development
commands and the ignored `.workspace/README.md`, when present, for this machine's
deployment boundary.

- Keep the website's Python environment separate from the parent maintenance
  engine: both packages use the `siftra` namespace. Use `.venv-dev` for development;
  do not install into an existing service environment or follow its `.venv` link.
- The other modules in `src/siftra/` support the website's existing compatibility
  engine. Long-lived metadata maintenance is developed and invoked from the parent
  repository. Do not create a second maintenance entrypoint in this package.
- Run the website `pytest` suite in this directory. For frontend changes and source
  relocation, run `npm test` and `npm run build` in `web/`. Build and inspect the
  website distribution separately from the parent maintenance distribution.
- GitHub publication must satisfy the parent
  [publication and redaction gate](../AGENTS.md#github-publication-and-redaction).
  Include website APIs, frontend bundles, source maps, documentation and release
  attachments in the review; browser-visible configuration must contain no real
  internal endpoints or private deployment values.

## Website behavior and deployment

After website frontend/API changes pass website `pytest` and `web/` `npm test && npm run build`, deploy directly using the existing release flow in `.workspace/README.md` and verify the live site, unless the user explicitly asks for preview-only. Public GitHub `git push` still requires explicit user request and the redaction gate.

The browser uses `siftra web`; see `docs/web.md`. Reader and administrator listeners
have separate routes and sessions. Use existing queue hooks for metadata writes
and preserve event versions when acknowledging index updates. Report search
backfill and synchronization separately from maintenance progress.

Website deployment does not start or resume metadata collection. Explicitly enabled
resource providers may queue the single article opened by a reader, without
starting whole-library work. Private providers retain their own source, environment
and deployment instructions; a checkout alone does not configure one.

Reserved `papers.has_pdf` and `papers.pdf_path` are nullable deployment annotations.
Public metadata writes preserve them and keep them outside exported article JSON.

Author browsing and GET requests remain read-only; the explicit profile button
may enqueue one verified identity. Authorized curated backfill shares that queue,
only filling never-attempted profiles; successful profiles are refreshed manually.
Do not expand coauthors or start whole-library collection without a separate request. The optional schema has its own version and must not
advance the paper schema. No profile images or image URLs enter storage, snapshots,
logs or responses. Page visits never collect source data; only explicit POST actions enqueue work.

Keep `.workspace` and any runtime links private and ignored. Workspace maintenance
must not recursively change their targets. Existing service releases and private
state remain at their configured locations; source relocation does not change
network routes, accounts, paused jobs or deployment authorization.

Preserve request isolation, explicit UI/API errors and background-task retry contracts.

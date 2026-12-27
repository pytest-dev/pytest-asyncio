# How this folder is managed

## Adding change notes with PRs

It is important to maintain a changelog to explain to users what changed
between versions.

To avoid merge conflicts, we use
[Towncrier](https://towncrier.readthedocs.io/en/stable/) to maintain our
changelog.

Towncrier uses separate files, "news fragments", for each pull request. On
release, those fragments are compiled into `docs/reference/changelog.md`.

You don't need to install Towncrier to contribute, you just have to follow some
simple rules!

- In your pull request, add a new file into `changelog.d/` with a filename
  formatted as `$NUMBER.$CATEGORY.md`.

  - The number is the PR number or issue number which your PR addresses.

  - The category is `security`, `removed`, `deprecated`, `added`, `changed`,
    `fixed`, or `downstream`. See the categories below for guidance.

  - For example, if your PR fixes bug #404, the change note should be named
    `changelog.d/404.fixed.md`.

- If multiple issues are addressed, create a symlink to the change note with
  another issue number in the name. Towncrier will automatically merge files
  into one entry with multiple links.

- Write in Markdown and match the style of existing change log entries.

You can preview how your fragment will render by running:

```console
$ towncrier build --draft --version DRAFT_VERSION
```

Install Towncrier first if needed, for example with
`uv tool install towncrier`.

### Categories

The categories for change notes are defined as follows.

- `security`: Security fixes and vulnerability-related changes.

- `removed`: Features or support that have been removed.

- `deprecated`: Declarations of future removals and deprecated behavior.

- `added`: New features, APIs, or support.

- `changed`: Changes to existing behavior.

- `fixed`: Fixes for bugs or other incorrect behavior.

- `downstream`: Notes for downstream packagers about packaging, dependencies,
  or tooling changes.

Sometimes it's not clear which category to use for a change. Do your best and a
maintainer can discuss this with you during review.

### Examples

Example fixed entry, `123.fixed.md`:

```md
Fixed cancelled async fixture setup and teardown so other fixtures continue to
be torn down correctly.
```

Example changed entry, `124.changed.md`:

```md
Using `@pytest.fixture` on async fixtures in strict mode now raises
`pytest.UsageError` instead of `PytestDeprecationWarning`.
```

Example downstream entry, `125.downstream.md`:

```md
Added dependency on `myst-parser >= 5.1` to render the contributing guide in
the documentation.
```

### Rationale

When making a change to `pytest-asyncio`, it is important to communicate the
differences that end-users will experience in a manner that they can
understand.

Details of the change that are primarily of interest only to `pytest-asyncio`
developers may be irrelevant to most users, and if so, then those details can
be omitted from the change notes. Then, when the maintainers publish a new
release, they'll automatically use these records to compose a change log for
the respective version.

We write change notes in the past tense because this suits the users who will
be reading these notes. Combined with others, the notes will be a part of the
"news digest" telling the readers what **changed** in a specific version of
`pytest-asyncio` since the previous version.

This methodology has several benefits, including those covered by the
[Towncrier Philosophy](https://towncrier.readthedocs.io/en/stable/#philosophy):

- Change notes separate the user-facing description of changes from the
  implementation details. Details go into the git history, but users aren't
  expected to care about them.

- The release engineer may not have been involved in each issue and pull
  request. Writing the notes early in the process involves the developers in
  the best position to write good notes.

- Describing a change can help during code review. The reviewer can better
  identify which effects of a change were intentional and which were not.

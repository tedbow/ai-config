# Drupal core sites

Read this when the issue is in the `drupal` project (Drupal core itself). Core
sites are laid out and driven differently from contrib sites. Shared by
`work-on-mr` and `review-issue`.

## Recognising one

- The issue URL is `https://www.drupal.org/project/drupal/issues/<n>`, or
- the site's `.site-meta.json` has `"core_site": true`.

## Creating one

```bash
do.php site:clone {{site_dir}} --issue-url={{issue_url}} --no-open
```

- `do.php` adds the `core-` prefix to the directory name if it is missing. The
  prefix is not cosmetic: the web server routes `core-*.test` to PHP 8.5.
- The clone comes from the `drupal-<target branch>` template (e.g.
  `drupal-main`). If the template is missing, accept the offer to build it
  (about a minute; it is a full clone of core, never shallow).
- The MR branch is checked out for you, and Drupal is installed on sqlite as
  `admin` / `admin`.

## Layout

- The site directory **is** the git checkout. There is no
  `modules/contrib/<project>`: run git commands in the site root.
- `vendor/`, `sites/default/files`, `settings.php`, `core/phpunit.xml` and
  `.site-meta.json` are in `.git/info/exclude`. `git status` should be clean
  after setup; anything it shows is a real change.

## PHP: never use bare `php`

Core `main` needs PHP >= 8.5 and the default `php` on the PATH is older. Read
the binary from `.site-meta.json` (`php` key) and use it for every command:

```bash
PHP=$(php -r 'echo json_decode(file_get_contents(".site-meta.json"))->php;')
$PHP "$(command -v composer)" install
$PHP vendor/bin/phpunit -c core core/modules/<module>/tests/
$PHP vendor/bin/dr <command>
```

Scripts with a `#!/usr/bin/env php` shebang (`vendor/bin/dr`,
`vendor/bin/phpunit`) pick up the wrong PHP when run directly. A
`CompileError` or "requires PHP >= 8.5" message means a bare `php` slipped in.

## CLI: `dr`, not Drush

Core sites have no Drush. `vendor/bin/dr` (Drupal 11.4+) covers the common
cases, with the same aliases:

| Need | Command |
|---|---|
| Login link | `dr uli --url=http://{{site_dir}}.test` |
| Rebuild caches | `dr cr` |
| Install / uninstall a module | `dr en <module>` / `dr pmu <module>` |
| Reinstall the site | remove `sites/default/files` and `sites/default/settings.php`, then `dr install standard --password=admin` |
| Cron, status | `dr cron`, `dr status` |

There is no equivalent of `drush sql:*`, `php:eval` or `watchdog:show`.

## Tests

- `core/phpunit.xml` is already written with `SIMPLETEST_BASE_URL` and
  `SIMPLETEST_DB`, so functional tests need no extra environment.
- Run the tests that match the change: for `core/modules/<m>/src/...`, run
  `core/modules/<m>/tests/`.
- **Check for skipped tests.** A green pipeline says nothing about a test that
  calls `markTestSkipped()`. Grep the tests an MR touches for it, and if one is
  skipped, remove the skip locally, run it, and restore the file.

## Code checks

Use core's own script in place of the contrib `phpcs` / `phpstan` commands:

```bash
./core/scripts/dev/commit-code-check.sh
```

It does not run PHPUnit.

## Posting to drupal.org

`core/AGENTS.md` in the checkout sets rules for anything published on a core
issue or MR (length, style, a disclosure line, no LLM credit trailers in
commits). Read it before drafting a comment, MR note or commit message for
core, and tell the user its rule that prose should be rewritten in their own
words before posting.

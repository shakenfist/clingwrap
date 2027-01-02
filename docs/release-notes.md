# Release Notes

Notes for each release, written as changes land rather than at tag time.
Entries describe what an operator or a `.cwd` author would notice; the commit
history is the record of everything else.

## 2.2 (unreleased)

### Changes which can alter an existing bundle

**Directory jobs now honour their configured `destination`.** Previously a
`directory` job whose `source` was an absolute path discarded `destination`
entirely, because `os.path.join` drops everything before an absolute
component. Files were stored mirroring their path on disk instead.

For every configuration clingwrap ships, and for any configuration following
the documented convention of a `destination` that mirrors `source` without
its leading slash, the member names are unchanged -- `ZipFile.write()` was
already stripping the leading separator, so the two agreed. All 18
`directory` entries across both built-in examples are in that category, so no
built-in bundle changes layout.

Two kinds of custom configuration do change:

- A `destination` which does **not** mirror its `source` now takes effect.
  `source: /var/log/apache2` with `destination: web-logs` used to produce
  `var/log/apache2/access.log` and now produces `web-logs/access.log`.
- A **relative** `source`, which the documentation has always said should be
  absolute, changes shape: `source: logs` with `destination: bundle` used to
  produce `bundle/logs/a` and now produces `bundle/a`. The new behaviour is
  the consistent one.

Check any `.cwd` of your own whose `destination` is not its `source` minus a
leading slash, and anything downstream which reads a bundle by path.

**A configuration with an error is now refused outright.** Clingwrap
validates every job before it creates the output file and exits without
collecting anything if any of them is unusable, reporting all the problems it
found at once. Previously a bad job could abort the run partway through, or
be skipped with only a line in the log, leaving a bundle which looked
complete and was quietly missing something. Anything automated which treated
a clingwrap failure as "no bundle, carry on" will now see that failure
earlier and more often, which is the point.

The checks are: a missing or unknown `type`; a missing `name`; a missing
`source`, `destination` or `command` where the job's type needs one; a
`destination` which is absolute, starts with a drive letter, or contains a
`..` component; and an `exclude` which is not a valid regular expression.
Note that `exclude` takes a regular expression and not a glob, so a
long-standing `*.lock` is now reported as the error it always was.

Jobs produced by a `shell_emitter` while the bundle is being collected cannot
be checked up front. Those are validated as they arrive: one that cannot be
run is recorded in `clingwrap.log` with `Skipping job:` and skipped, and the
collection continues.

### Fixes

**Symlinks are no longer followed out of a gathered directory.** `os.walk`
lists a symlinked file among a directory's files and `ZipFile.write` stores
the target's contents, so a link could pull a file from outside the
directory into the bundle under a name that looked local -- a link under
`/etc/apache2` to a key in `/etc/ssl/private` would store that key as though
it were an Apache config. A link is now followed only while its target, with
the whole chain resolved, stays inside `source`. Links pointing back inside,
such as everything in `/etc/apache2/sites-enabled`, are unaffected. Skipped
links are logged with the path they resolved to.

**Two jobs on one destination no longer lose a file.** `zipfile` wrote both
entries, warned only on stderr, and left extraction last-wins. Every copy is
now kept, with the second and later ones given a numeric suffix
(`etc/shared.conf.1`) and the rename recorded in `clingwrap.log`. A suffix in
a bundle means two jobs collided and the configuration is worth fixing.

### Documentation

`docs/command-types.md` now states how member names are composed, documents
symlink handling, and says that `exclude` is an unbounded regular expression
evaluated once per path. `docs/configuration.md` gains sections on
validation and colliding destinations.

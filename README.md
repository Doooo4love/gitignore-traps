# gitignore-traps

I once spent an embarrassing amount of time trying to commit one file
out of a build directory. The `.gitignore` said:

```
build/
!build/keep.txt
```

That looks right. It is also completely useless: git never looks
inside an excluded directory, so the negation on the second line
never gets a chance to match anything. `git status` just kept not
showing the file, and git had nothing to say about why. (The fix, if
you're wondering, is `build/*` instead of `build/` — exclude the
contents, not the directory, and then the negation works.)

That class of bug is what this tool is for. `.gitignore` patterns
almost never error. They just quietly mean something slightly
different from what you wrote: `docs/generated` is anchored to the
repo root because of the slash in the middle, `src/**.py` doesn't
recurse because `**` only means "any depth" as a whole path
component, `dist\output` matches a file literally named
`distoutput` because backslash is an escape character, and `.*`
happily ignores your `.gitignore` itself.

gitignore-traps does two things. It explains whether a given path is
ignored by a `.gitignore` file and names the exact pattern and line
that decided it. And it lints the file for the traps above, with rule
ids you can grep for. Standard-library Python 3.9+, no dependencies,
read-only.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/gitignore-traps
gitignore-traps --explain build/keep.txt
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/gitignore-traps
cd gitignore-traps
python3 -m gitignore_traps --explain build/keep.txt
```

## What it looks like

Given this `.gitignore`:

```
build/
!build/keep.txt
*.log
!keep.log
```

```console
$ gitignore-traps --explain build/keep.txt
path:    build/keep.txt
verdict: ignored
deciding pattern: line 1: build/
why: 'build/' (line 1) excludes the directory 'build/', and git never looks inside an excluded directory, so everything under it is ignored. The negation '!build/keep.txt' (line 2) matches this path but cannot re-include it while 'build/' stays excluded. To bring back individual files, exclude the contents instead of the directory itself ('build/*' rather than 'build/'), then negate the files you want.
matching patterns:
  line 1: build/ (matches directory build/)
  line 2: !build/keep.txt (matches the path itself)
```

Paths are relative to the directory containing the `.gitignore`.
Add a trailing slash to ask about a directory (`--explain build/`).
Use `--file` to point at a different file, e.g. a nested
`.gitignore` or your global excludes file.

Run it with no `--explain` and it lints the file instead. There's a
deliberately awful example in `examples/`:

```console
$ gitignore-traps --file examples/gitignore.example
examples/gitignore.example:4: error dead-negation-parent-excluded: this negation can never re-include anything: 'build/' (line 3) excludes the directory 'build/' and git never looks inside an excluded directory; exclude the contents instead ('build/*') and then negate the files you want back
examples/gitignore.example:6: info duplicate-pattern: same pattern as line 5; the later copy changes nothing
examples/gitignore.example:7: info anchored-by-slash: a slash in the middle anchors the pattern to the directory containing this .gitignore, so it won't match the same path nested deeper; prefix with '**/' if you meant any depth
examples/gitignore.example:7: warning invalid-double-star: '**' only means 'any depth' as a whole path component ('**/foo', 'foo/**', 'a/**/b'); inside '**.py' git treats it as a regular '*', which doesn't cross '/'
examples/gitignore.example:8: info anchored-by-slash: a slash in the middle anchors the pattern to the directory containing this .gitignore, so it won't match the same path nested deeper; prefix with '**/' if you meant any depth
examples/gitignore.example:9: warning windows-backslash: backslash is an escape character in .gitignore, not a path separator: '\o' just means a literal 'o', so this pattern actually matches 'distoutput'; use '/' for directories
examples/gitignore.example:10: warning dir-only-looks-like-file: trailing '/' means this only matches directories, so a file matching '*.tmp' is not ignored; drop the slash if you meant files
examples/gitignore.example:10: info trailing-spaces: git silently strips the 3 trailing space(s); if the name really ends with a space, escape it as '\ '
examples/gitignore.example:11: warning ignores-gitignore: this pattern also matches .gitignore itself; if .gitignore isn't tracked yet, git will never offer to add it (already-tracked files are unaffected)
examples/gitignore.example:12: info whitespace-only-line: line contains only spaces, which git strips, making it a blank line; harmless, but probably not what was intended
examples/gitignore.example:13: warning leading-whitespace: pattern starts with whitespace, which git treats as part of the pattern, so it only matches names that start with a space or tab; indentation doesn't work here, and ' # ...' is a pattern, not a comment
examples/gitignore.example:14: info dead-negation: nothing earlier in this file ignores 'nothing-ignored-this.txt', so this negation has no effect here (it could still matter against a parent .gitignore or global excludes)
12 finding(s): 1 error(s), 5 warning(s), 6 info
```

Both modes support `--format json` if you want to feed the results
into something else.

## Rules

| Rule | Severity | What it catches |
| --- | --- | --- |
| `dead-negation-parent-excluded` | error | A negation like `!build/keep.txt` under an excluded directory (`build/`), which can never re-include anything |
| `windows-backslash` | warning | `dist\output` and friends; backslash escapes the next character instead of separating directories |
| `invalid-double-star` | warning | `**` inside a component (`src/**.py`, `a**b`), where git treats it as a regular `*` |
| `dir-only-looks-like-file` | warning | `*.log/` — trailing slash means directories only, so log files are not ignored |
| `ignores-gitignore` | warning | A pattern (often `.*`) that matches `.gitignore` itself |
| `ignores-everything` | warning | `*` or `**` with no negations after it |
| `leading-whitespace` | warning | Indented patterns; git treats the leading space as part of the pattern, and ` # ...` is not a comment |
| `trailing-tab` | warning | Git strips trailing spaces but not tabs, so a trailing tab becomes part of the pattern |
| `anchored-by-slash` | info | `docs/generated` is anchored to the `.gitignore`'s directory because of the middle slash |
| `dead-negation` | info | A negation that re-includes something nothing earlier in the file ignored |
| `duplicate-pattern` | info | The same pattern twice, with nothing in between that makes the second copy meaningful |
| `ignores-dot-git` | info | A pattern matching `.git/`, which git never tracks anyway |
| `trailing-spaces` | info | Trailing spaces git silently strips (escape them as `\ ` if the name really ends with one) |
| `whitespace-only-line` | info | A line of spaces, which git treats as blank |
| `bom` | info | A UTF-8 byte order mark at the start of the file; git strips it, other tools don't all cope |
| `crlf-line-endings` | info | CRLF line endings; git strips the `\r`, but mixed endings make diffs noisy |

The `info` rules are mostly "did you know" notes — an anchored
pattern is often exactly what you wanted — so they don't affect the
exit code.

## Exit codes

- `0` — lint found no errors or warnings, or the explained path is
  not ignored
- `1` — lint found at least one error or warning, or the explained
  path is ignored
- `2` — usage error, or the file couldn't be read

## Limitations

Honest list, because a tool about silent surprises shouldn't have
its own:

- **Already-tracked files stay tracked.** If a file is in the index,
  no `.gitignore` pattern will stop git from showing changes to it;
  you need `git rm --cached`. This tool explains patterns, not index
  state, so "not ignored" here doesn't mean git will offer the file
  if it's already tracked, and "ignored" doesn't untrack anything.
- **One file at a time.** Real git also reads nested `.gitignore`
  files, `.git/info/exclude`, and your global excludes file
  (`core.excludesFile`). This tool only reads the file you point it
  at (`--file`, default `.gitignore`), so a path it calls "not
  ignored" could still be ignored by one of those.
- **Case sensitivity follows the filesystem in real git**
  (`core.ignorecase`). This tool always matches case-sensitively,
  which is what git does on a typical Linux checkout.
- It doesn't check whether the paths in your patterns exist, and it
  doesn't model submodules or symlinks.

Matching semantics follow `gitignore(5)` — comments and `\#`/`\!`
escapes, negations, directory-only patterns, anchoring, `*`/`?` not
crossing `/`, `**` in its valid positions, character classes
(including ranges, `[!...]`/`[^...]` negation, and POSIX classes
like `[[:alpha:]]`), trailing-space handling, last matching pattern
wins, and the excluded-parent-directory rule — and were spot-checked
against `git check-ignore`.

## Development

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).

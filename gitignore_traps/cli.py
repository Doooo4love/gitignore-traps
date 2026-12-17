"""Explain .gitignore decisions and flag patterns that don't do what
their author probably meant.

Standard library only, read-only, no network. Matching follows the
semantics documented in gitignore(5) and was spot-checked against
``git check-ignore``.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field

__version__ = "0.1.0"

# Characters a backslash can meaningfully escape in a gitignore pattern.
# A backslash before anything else is usually a Windows path separator
# that wandered in, because git treats "\x" as a literal "x".
_ESCAPABLE = set("#! \\*?[]-")

# Extensions that make a directory-only pattern like "*.log/" look like
# it was meant for a file.
_FILE_EXTENSIONS = {
    "log", "txt", "csv", "tsv", "json", "xml", "yml", "yaml", "toml",
    "ini", "cfg", "env", "pyc", "pyo", "tmp", "temp", "bak", "swp",
    "db", "sqlite", "sqlite3", "jpg", "jpeg", "png", "gif", "pdf",
    "zip", "tar", "gz", "bz2", "xz", "exe", "dll", "so", "dylib",
    "o", "a", "class", "jar", "war", "md", "rst", "html", "css",
    "js", "map", "lock", "pid", "sock", "dump", "bin", "dat",
}

_POSIX_CLASSES = {
    "alpha": "A-Za-z",
    "digit": "0-9",
    "alnum": "A-Za-z0-9",
    "upper": "A-Z",
    "lower": "a-z",
    "xdigit": "A-Fa-f0-9",
    "space": r"\s",
    "blank": r" \t",
    "cntrl": r"\x00-\x1f\x7f",
    "graph": r"!-~",
    "print": r" -~",
    "punct": r"!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~",
    "word": "A-Za-z0-9_",
}


@dataclass
class Pattern:
    """One effective (non-comment, non-blank) line of a .gitignore."""

    line_no: int
    raw: str            # the line as written, minus line ending / BOM
    body: str           # pattern text after !, trailing / and leading /
    negated: bool = False
    dir_only: bool = False
    anchored: bool = False
    regex: object = None  # compiled, full-match against the target

    @property
    def display(self):
        return self.raw.strip()


@dataclass
class Finding:
    line_no: int
    severity: str       # "error", "warning" or "info"
    rule: str
    message: str

    def to_dict(self):
        return {"line": self.line_no, "severity": self.severity,
                "rule": self.rule, "message": self.message}


@dataclass
class ParsedFile:
    patterns: list = field(default_factory=list)   # list[Pattern]
    # Raw-line facts the linter needs, keyed by line number.
    line_notes: dict = field(default_factory=dict)
    has_bom: bool = False
    crlf_lines: list = field(default_factory=list)


@dataclass
class Explanation:
    path: str
    is_dir: bool
    ignored: bool
    deciding: object = None     # Pattern or None
    reason: str = ""
    matches: list = field(default_factory=list)  # list[dict]

    def to_dict(self):
        deciding = None
        if self.deciding is not None:
            deciding = {"line": self.deciding.line_no,
                        "pattern": self.deciding.display,
                        "negated": self.deciding.negated}
        return {"path": self.path, "is_dir": self.is_dir,
                "ignored": self.ignored,
                "deciding_pattern": deciding,
                "reason": self.reason,
                "matches": self.matches}


# --------------------------------------------------------------------------
# Pattern translation
# --------------------------------------------------------------------------

def _translate_class(comp, i):
    """Translate a [...] class starting at comp[i].

    Returns (regex_source, next_index), or (None, i) if the class is
    never closed, in which case git treats the '[' as a literal.
    """
    n = len(comp)
    j = i + 1
    negated = False
    if j < n and comp[j] in "!^":
        negated = True
        j += 1
    pieces = []
    if j < n and comp[j] == "]":
        pieces.append(re.escape("]"))
        j += 1
    closed = False
    while j < n:
        if comp[j] == "]":
            closed = True
            j += 1
            break
        if comp[j:j + 2] == "[:":
            end = comp.find(":]", j + 2)
            if end != -1 and comp[j + 2:end] in _POSIX_CLASSES:
                pieces.append(_POSIX_CLASSES[comp[j + 2:end]])
                j = end + 2
                continue
        if j + 2 < n and comp[j + 1] == "-" and comp[j + 2] != "]":
            lo, hi = comp[j], comp[j + 2]
            if lo <= hi:
                pieces.append("%s-%s" % (re.escape(lo), re.escape(hi)))
            else:
                pieces.append(re.escape(lo) + r"\-" + re.escape(hi))
            j += 3
            continue
        pieces.append(re.escape(comp[j]))
        j += 1
    if not closed or not pieces:
        return None, i
    # A character class never matches '/', even if a range spans it.
    if negated:
        return "(?![/])[^%s/]" % "".join(pieces), j
    return "(?![/])[%s]" % "".join(pieces), j


def _translate_component(comp):
    """Translate one path component (no unescaped '/') to regex source."""
    out = []
    i, n = 0, len(comp)
    while i < n:
        c = comp[i]
        if c == "*":
            # A run of asterisks inside a component is just a regular
            # asterisk as far as git is concerned; '**' only means
            # "any depth" when it is the whole component.
            while i < n and comp[i] == "*":
                i += 1
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            regex, nxt = _translate_class(comp, i)
            if regex is None:
                out.append(re.escape("["))
                i += 1
            else:
                out.append(regex)
                i = nxt
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(comp[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _is_double_star(comp):
    # '**' as a whole component matches across directories. Git also
    # treats '***' and longer all-asterisk components that way.
    return len(comp) >= 2 and set(comp) == {"*"}


def _pattern_regex(body, anchored):
    """Compile a pattern body to a full-match regex.

    Anchored patterns match against the whole path relative to the
    .gitignore's directory; unanchored ones against the final path
    component (they contain no slash, so they are a single component).
    """
    if not body:
        return re.compile(r"(?!)")  # matches nothing, e.g. a lone '!'
    parts = body.split("/")
    out = ["^"]
    need_sep = False
    for idx, comp in enumerate(parts):
        if _is_double_star(comp):
            if len(parts) == 1:
                out.append(".*")
                need_sep = False
            elif idx == 0:
                out.append("(?:.*/)?")   # '**/foo': foo at any depth
                need_sep = False
            elif idx == len(parts) - 1:
                out.append("/.*")        # 'a/**': everything inside a
                need_sep = False
            else:
                out.append("/(?:.*/)?")  # 'a/**/b': also matches a/b
                need_sep = False
        else:
            if need_sep:
                out.append("/")
            out.append(_translate_component(comp))
            need_sep = True
    out.append("$")
    return re.compile("".join(out))


def _strip_trailing_spaces(line):
    """Git ignores trailing spaces unless escaped with a backslash.

    Returns (stripped_line, number_of_spaces_stripped).
    """
    end = len(line)
    stripped = 0
    while end > 0 and line[end - 1] == " ":
        # Count backslashes immediately before this space; an odd
        # count means the space itself is escaped and stays.
        backslashes = 0
        k = end - 2
        while k >= 0 and line[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 1:
            break
        end -= 1
        stripped += 1
    return line[:end], stripped


def parse_text(text):
    """Parse .gitignore contents into a ParsedFile."""
    parsed = ParsedFile()
    if text.startswith("\ufeff"):
        parsed.has_bom = True
        text = text[1:]
    lines = text.split("\n")
    # A final newline produces a trailing empty piece that is not a line.
    if lines and lines[-1] == "":
        lines.pop()
    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line
        if line.endswith("\r"):
            parsed.crlf_lines.append(line_no)
            line = line[:-1]
        notes = {}
        parsed.line_notes[line_no] = notes
        if line.startswith("#"):
            notes["kind"] = "comment"
            continue
        stripped, n_spaces = _strip_trailing_spaces(line)
        if stripped == "":
            notes["kind"] = "blank"
            if line:
                notes["whitespace_only"] = True
            continue
        notes["kind"] = "pattern"
        if n_spaces:
            notes["trailing_spaces"] = n_spaces
        if stripped.endswith("\t") and stripped.strip():
            notes["trailing_tab"] = True
        body = stripped
        negated = False
        if body.startswith("!"):
            negated = True
            body = body[1:]
        dir_only = False
        if body.endswith("/") and len(body) > 1:
            dir_only = True
            body = body[:-1]
        anchored = "/" in body
        if body.startswith("/"):
            body = body[1:]
        pattern = Pattern(line_no=line_no, raw=line, body=body,
                          negated=negated, dir_only=dir_only,
                          anchored=anchored)
        pattern.regex = _pattern_regex(body, anchored)
        parsed.patterns.append(pattern)
    return parsed


def matches(pattern, path, is_dir):
    """Does this pattern match path (relative, '/'-separated)?"""
    if pattern.dir_only and not is_dir:
        return False
    target = path if pattern.anchored else path.rsplit("/", 1)[-1]
    return pattern.regex.match(target) is not None


def _last_match(patterns, path, is_dir):
    deciding = None
    for pattern in patterns:
        if matches(pattern, path, is_dir):
            deciding = pattern
    return deciding


# --------------------------------------------------------------------------
# Explain
# --------------------------------------------------------------------------

def _describe(pattern):
    bits = []
    if pattern.negated:
        bits.append("negation")
    if pattern.dir_only:
        bits.append("directory-only")
    if pattern.anchored and not pattern.body.startswith("**/"):
        bits.append("anchored to the .gitignore's directory")
    elif not pattern.anchored:
        bits.append("unanchored, matches that name at any depth")
    return ", ".join(bits)


def explain_path(parsed, path):
    """Decide whether path is ignored, and say exactly why.

    path is relative to the directory containing the .gitignore; a
    trailing '/' marks it as a directory.
    """
    is_dir = path.endswith("/")
    clean = path.strip("/")
    while clean.startswith("./"):
        clean = clean[2:]
    if not clean or ".." in clean.split("/"):
        raise ValueError(
            "path must be relative to the .gitignore's directory, "
            "without '..' components: %r" % path)
    components = clean.split("/")
    result = Explanation(path=clean, is_dir=is_dir, ignored=False)

    def record(pattern, matched_what):
        result.matches.append({
            "line": pattern.line_no,
            "pattern": pattern.display,
            "negated": pattern.negated,
            "matched": matched_what,
        })

    # Git never descends into an excluded directory, so an excluded
    # ancestor settles the question no matter what negations follow.
    for depth in range(1, len(components)):
        ancestor = "/".join(components[:depth])
        deciding = _last_match(parsed.patterns, ancestor, is_dir=True)
        if deciding is not None and not deciding.negated:
            result.ignored = True
            result.deciding = deciding
            record(deciding, "directory %s/" % ancestor)
            reason = (
                "'%s' (line %d) excludes the directory '%s/', and git "
                "never looks inside an excluded directory, so "
                "everything under it is ignored."
                % (deciding.display, deciding.line_no, ancestor))
            blocked = [p for p in parsed.patterns
                       if p.negated and matches(p, clean, is_dir)]
            for negation in blocked:
                record(negation, "the path itself")
                reason += (
                    " The negation '%s' (line %d) matches this path "
                    "but cannot re-include it while '%s/' stays "
                    "excluded. To bring back individual files, "
                    "exclude the contents instead of the directory "
                    "itself ('%s/*' rather than '%s/'), then negate "
                    "the files you want."
                    % (negation.display, negation.line_no, ancestor,
                       ancestor, ancestor))
            result.reason = reason
            return result

    deciding = None
    for pattern in parsed.patterns:
        if matches(pattern, clean, is_dir):
            deciding = pattern
            record(pattern, "the path itself")
    result.deciding = deciding
    if deciding is None:
        result.reason = ("No pattern matches '%s', so git will offer "
                         "it as an untracked file." % clean)
        if not is_dir:
            dir_only = [p for p in parsed.patterns
                        if p.dir_only and matches(p, clean, is_dir=True)]
            if dir_only:
                result.reason += (
                    " Note: '%s' (line %d) is directory-only; if "
                    "'%s' is a directory it is ignored -- pass '%s/' "
                    "to check it as one."
                    % (dir_only[-1].display, dir_only[-1].line_no,
                       clean, clean))
    elif deciding.negated:
        result.ignored = False
        earlier = [p for p in parsed.patterns
                   if p.line_no < deciding.line_no and not p.negated
                   and matches(p, clean, is_dir)]
        if earlier:
            result.reason = (
                "'%s' (line %d) would ignore it, but the negation "
                "'%s' (line %d) comes later and the last matching "
                "pattern wins, so it is not ignored."
                % (earlier[-1].display, earlier[-1].line_no,
                   deciding.display, deciding.line_no))
        else:
            result.reason = (
                "Only the negation '%s' (line %d) matches, and "
                "nothing before it ignores this path, so it is not "
                "ignored." % (deciding.display, deciding.line_no))
    else:
        result.ignored = True
        description = _describe(deciding)
        result.reason = (
            "'%s' (line %d%s) is the last pattern that matches, so "
            "the path is ignored."
            % (deciding.display, deciding.line_no,
               "; " + description if description else ""))
    return result


# --------------------------------------------------------------------------
# Lint
# --------------------------------------------------------------------------

def _has_wildcards(text):
    return any(c in text for c in "*?[")


def _literal_prefix_components(pattern):
    """Leading path components of a pattern that contain no wildcards."""
    prefix = []
    for comp in pattern.body.split("/"):
        if _has_wildcards(comp):
            break
        prefix.append(comp)
    return prefix


def _unescape(text):
    out = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append(text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def lint(parsed):
    """Return a list of Finding for a parsed .gitignore."""
    findings = []

    def add(line_no, severity, rule, message):
        findings.append(Finding(line_no, severity, rule, message))

    if parsed.has_bom:
        add(1, "info", "bom",
            "file starts with a UTF-8 byte order mark; git strips it, "
            "so the first pattern still works, but it usually means "
            "an editor saved the file in a Windows encoding and other "
            "tools that read .gitignore don't all cope with it")
    if parsed.crlf_lines:
        first = parsed.crlf_lines[0]
        add(first, "info", "crlf-line-endings",
            "%d line(s) end with CRLF; git strips the '\\r', so the "
            "patterns still work, but mixed line endings make diffs "
            "noisy and not every tool that parses .gitignore is as "
            "forgiving" % len(parsed.crlf_lines))

    seen = {}  # (negated, body) -> line_no of last occurrence
    for pattern in parsed.patterns:
        notes = parsed.line_notes.get(pattern.line_no, {})
        raw = pattern.raw

        if raw[:1] in (" ", "\t"):
            add(pattern.line_no, "warning", "leading-whitespace",
                "pattern starts with whitespace, which git treats as "
                "part of the pattern, so it only matches names that "
                "start with a space or tab; indentation doesn't work "
                "here, and ' # ...' is a pattern, not a comment")
        if notes.get("trailing_spaces"):
            add(pattern.line_no, "info", "trailing-spaces",
                "git silently strips the %d trailing space(s); if the "
                "name really ends with a space, escape it as '\\ '"
                % notes["trailing_spaces"])
        if notes.get("trailing_tab"):
            add(pattern.line_no, "warning", "trailing-tab",
                "pattern ends with a tab; git only strips trailing "
                "spaces, so the tab is part of the pattern and this "
                "won't match the name you meant")

        # Backslashes that aren't escaping anything special.
        body_text = raw.strip()
        bad_backslash = None
        i = 0
        while i < len(body_text):
            if body_text[i] == "\\" and i + 1 < len(body_text):
                if body_text[i + 1] not in _ESCAPABLE:
                    bad_backslash = body_text[i + 1]
                    break
                i += 2
                continue
            i += 1
        if bad_backslash is not None:
            add(pattern.line_no, "warning", "windows-backslash",
                "backslash is an escape character in .gitignore, not "
                "a path separator: '\\%s' just means a literal '%s', "
                "so this pattern actually matches '%s'; use '/' for "
                "directories" % (bad_backslash, bad_backslash,
                                  _unescape(pattern.body)))

        for comp in pattern.body.split("/"):
            unescaped = re.sub(r"\\.", "", comp)
            if "**" in unescaped and not _is_double_star(comp):
                add(pattern.line_no, "warning", "invalid-double-star",
                    "'**' only means 'any depth' as a whole path "
                    "component ('**/foo', 'foo/**', 'a/**/b'); inside "
                    "'%s' git treats it as a regular '*', which "
                    "doesn't cross '/'" % comp)
                break

        if (pattern.anchored and not pattern.negated
                and not pattern.body.startswith("**/")
                and not raw.lstrip("!").startswith("/")):
            add(pattern.line_no, "info", "anchored-by-slash",
                "a slash in the middle anchors the pattern to the "
                "directory containing this .gitignore, so it won't "
                "match the same path nested deeper; prefix with "
                "'**/' if you meant any depth")

        if pattern.dir_only:
            last = pattern.body.rsplit("/", 1)[-1]
            if "." in last:
                ext = last.rsplit(".", 1)[-1].lower()
                if ext in _FILE_EXTENSIONS:
                    add(pattern.line_no, "warning",
                        "dir-only-looks-like-file",
                        "trailing '/' means this only matches "
                        "directories, so a file matching '%s' is not "
                        "ignored; drop the slash if you meant files"
                        % last)

        key = (pattern.negated, pattern.body, pattern.dir_only,
               pattern.anchored)
        if key in seen:
            between = [p for p in parsed.patterns
                       if seen[key] < p.line_no < pattern.line_no
                       and p.negated != pattern.negated]
            if not between:
                add(pattern.line_no, "info", "duplicate-pattern",
                    "same pattern as line %d; the later copy changes "
                    "nothing" % seen[key])
        seen[key] = pattern.line_no

    for line_no, notes in sorted(parsed.line_notes.items()):
        if notes.get("whitespace_only"):
            add(line_no, "info", "whitespace-only-line",
                "line contains only spaces, which git strips, making "
                "it a blank line; harmless, but probably not what "
                "was intended")

    # Patterns that ignore absolutely everything.
    everything_lines = set()
    for pattern in parsed.patterns:
        if (not pattern.negated and pattern.body in ("*", "**")
                and not pattern.dir_only):
            later_negations = [p for p in parsed.patterns
                               if p.negated
                               and p.line_no > pattern.line_no]
            if not later_negations:
                everything_lines.add(pattern.line_no)
                add(pattern.line_no, "warning", "ignores-everything",
                    "'%s' ignores everything, including .gitignore "
                    "itself; if this is meant to be a whitelist, the "
                    "negations need to re-include directories as "
                    "well as files ('!src/' before '!src/**')"
                    % pattern.display)

    # Does the file ignore .gitignore itself, or .git/?
    gitignore_verdict = explain_path(parsed, ".gitignore")
    gitignore_line = None
    if gitignore_verdict.ignored and gitignore_verdict.deciding:
        gitignore_line = gitignore_verdict.deciding.line_no
        if gitignore_line not in everything_lines:
            add(gitignore_line, "warning", "ignores-gitignore",
                "this pattern also matches .gitignore itself; if "
                ".gitignore isn't tracked yet, git will never offer "
                "to add it (already-tracked files are unaffected)")
    dot_git_verdict = explain_path(parsed, ".git/")
    if dot_git_verdict.ignored and dot_git_verdict.deciding:
        line = dot_git_verdict.deciding.line_no
        if line not in everything_lines and line != gitignore_line:
            add(line, "info", "ignores-dot-git",
                "this matches the .git directory, which git never "
                "tracks anyway, so the line does nothing")

    # Negations that can never do anything.
    for pattern in parsed.patterns:
        if not pattern.negated:
            continue
        parent_excluded = None
        if pattern.anchored:
            prefix = _literal_prefix_components(pattern)
            # Parents are the literal components above the target.
            # For a fully literal pattern the last component is the
            # target itself; for 'build/*.txt' the whole literal
            # prefix ('build') is a parent directory.
            if len(prefix) == len(pattern.body.split("/")):
                parents = prefix[:-1]
            else:
                parents = prefix
            for depth in range(1, len(parents) + 1):
                ancestor = "/".join(parents[:depth])
                deciding = _last_match(parsed.patterns, ancestor,
                                       is_dir=True)
                if deciding is not None and not deciding.negated:
                    parent_excluded = (ancestor, deciding)
                    break
        if parent_excluded is not None:
            ancestor, deciding = parent_excluded
            add(pattern.line_no, "error",
                "dead-negation-parent-excluded",
                "this negation can never re-include anything: '%s' "
                "(line %d) excludes the directory '%s/' and git "
                "never looks inside an excluded directory; exclude "
                "the contents instead ('%s/*') and then negate the "
                "files you want back"
                % (deciding.display, deciding.line_no, ancestor,
                   ancestor))
            continue
        earlier_positive = [p for p in parsed.patterns
                            if p.line_no < pattern.line_no
                            and not p.negated]
        if not earlier_positive:
            add(pattern.line_no, "info", "dead-negation",
                "negation with nothing before it in this file that "
                "ignores anything; it only matters if a parent "
                ".gitignore or a global excludes file ignores the "
                "path")
        elif not _has_wildcards(pattern.body):
            target = pattern.body
            if target and ".." not in target.split("/"):
                before = [p for p in parsed.patterns
                          if p.line_no < pattern.line_no]
                verdict = explain_path(
                    ParsedFile(patterns=before,
                               line_notes=parsed.line_notes),
                    target + ("/" if pattern.dir_only else ""))
                # An unanchored negation like '!keep.log' can also
                # re-include paths an earlier anchored pattern such
                # as 'build/keep.log' ignores, which the root-level
                # check above can't see. If any earlier pattern's
                # last component could match the target name, assume
                # the negation is alive rather than risk a false
                # positive.
                basename = target.rsplit("/", 1)[-1]
                could_match = any(
                    not p.negated and _pattern_regex(
                        p.body.rsplit("/", 1)[-1], False
                    ).match(basename)
                    for p in before)
                if not verdict.ignored and not could_match:
                    add(pattern.line_no, "info", "dead-negation",
                        "nothing earlier in this file ignores '%s', "
                        "so this negation has no effect here (it "
                        "could still matter against a parent "
                        ".gitignore or global excludes)" % target)

    findings.sort(key=lambda f: (f.line_no, f.rule))
    return findings


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _load(path):
    with open(path, "rb") as handle:
        data = handle.read()
    return parse_text(data.decode("utf-8", errors="surrogateescape"))


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="gitignore-traps",
        description="Explain whether a path is ignored by a "
                    ".gitignore file, and flag patterns that don't "
                    "do what their author probably meant.")
    parser.add_argument("--file", default=".gitignore", metavar="PATH",
                        help="the .gitignore file to read "
                             "(default: .gitignore)")
    parser.add_argument("--explain", metavar="PATH",
                        help="explain whether PATH (relative to the "
                             ".gitignore's directory; trailing '/' "
                             "for a directory) is ignored, and which "
                             "pattern decides it")
    parser.add_argument("--format", choices=("text", "json"),
                        default="text", help="output format")
    parser.add_argument("--version", action="version",
                        version="gitignore-traps " + __version__)
    args = parser.parse_args(argv)

    try:
        parsed = _load(args.file)
    except OSError as exc:
        print("gitignore-traps: cannot read %s: %s"
              % (args.file, exc.strerror or exc), file=sys.stderr)
        return 2

    if args.explain is not None:
        try:
            result = explain_path(parsed, args.explain)
        except ValueError as exc:
            print("gitignore-traps: %s" % exc, file=sys.stderr)
            return 2
        if args.format == "json":
            print(json.dumps(result.to_dict(), indent=2))
        else:
            print("path:    %s%s" % (result.path,
                                      "/" if result.is_dir else ""))
            print("verdict: %s" % ("ignored" if result.ignored
                                   else "not ignored"))
            if result.deciding is not None:
                print("deciding pattern: line %d: %s"
                      % (result.deciding.line_no,
                         result.deciding.display))
            else:
                print("deciding pattern: none")
            print("why: %s" % result.reason)
            if result.matches:
                print("matching patterns:")
                for match in result.matches:
                    print("  line %d: %s (matches %s)"
                          % (match["line"], match["pattern"],
                             match["matched"]))
        return 1 if result.ignored else 0

    findings = lint(parsed)
    summary = {"error": 0, "warning": 0, "info": 0}
    for finding in findings:
        summary[finding.severity] += 1
    if args.format == "json":
        print(json.dumps({
            "file": args.file,
            "findings": [f.to_dict() for f in findings],
            "summary": summary,
        }, indent=2))
    elif not findings:
        print("%s: no traps found" % args.file)
    else:
        for finding in findings:
            print("%s:%d: %s %s: %s"
                  % (args.file, finding.line_no, finding.severity,
                     finding.rule, finding.message))
        print("%d finding(s): %d error(s), %d warning(s), %d info"
              % (len(findings), summary["error"], summary["warning"],
                 summary["info"]))
    # Info findings alone don't fail the run; they're mostly "did you
    # know" notes on patterns that are often intentional.
    return 1 if summary["error"] or summary["warning"] else 0


if __name__ == "__main__":
    sys.exit(main())

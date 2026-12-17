import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from gitignore_traps.cli import explain_path, lint, main, parse_text


def ignored(text, path):
    return explain_path(parse_text(text), path).ignored


def rules(text):
    return [f.rule for f in lint(parse_text(text))]


class MatchingTests(unittest.TestCase):
    def test_comment_and_blank_lines(self):
        self.assertFalse(ignored("# *.log\n\n", "a.log"))

    def test_escaped_hash_is_a_pattern(self):
        self.assertTrue(ignored("\\#hash\n", "#hash"))
        self.assertFalse(ignored("\\#hash\n", "hash"))

    def test_escaped_bang_is_a_pattern(self):
        self.assertTrue(ignored("\\!bang\n", "!bang"))

    def test_unanchored_matches_at_any_depth(self):
        self.assertTrue(ignored("*.log\n", "a/b/c.log"))
        self.assertTrue(ignored("build\n", "x/build/output.o"))

    def test_pattern_without_slash_excludes_directory_contents(self):
        self.assertTrue(ignored("build\n", "build/keep.txt"))

    def test_leading_slash_anchors_to_root(self):
        self.assertTrue(ignored("/*.log\n", "a.log"))
        self.assertFalse(ignored("/*.log\n", "sub/a.log"))

    def test_middle_slash_anchors_to_root(self):
        self.assertTrue(ignored("doc/frotz\n", "doc/frotz"))
        self.assertFalse(ignored("doc/frotz\n", "x/doc/frotz"))

    def test_dir_only_pattern(self):
        self.assertTrue(ignored("build/\n", "build/"))
        self.assertTrue(ignored("build/\n", "build/keep.txt"))
        self.assertFalse(ignored("build/\n", "build"))
        self.assertFalse(ignored("data.csv/\n", "data.csv"))

    def test_star_does_not_cross_slash(self):
        self.assertTrue(ignored("src/*.py\n", "src/main.py"))
        self.assertFalse(ignored("src/*.py\n", "src/pkg/main.py"))

    def test_question_mark_single_char_not_slash(self):
        self.assertTrue(ignored("file?.txt\n", "file1.txt"))
        self.assertFalse(ignored("file?.txt\n", "file12.txt"))
        self.assertFalse(ignored("a?b\n", "a/b"))

    def test_star_matches_dotfiles(self):
        self.assertTrue(ignored("*\n", ".hidden"))
        self.assertTrue(ignored(".*\n", ".gitignore"))

    def test_double_star_leading(self):
        self.assertTrue(ignored("**/foo\n", "foo"))
        self.assertTrue(ignored("**/foo\n", "a/b/foo"))

    def test_double_star_trailing(self):
        self.assertTrue(ignored("a/**\n", "a/b"))
        self.assertTrue(ignored("a/**\n", "a/b/c/d"))
        self.assertFalse(ignored("a/**\n", "a"))
        self.assertFalse(ignored("a/**\n", "a/"))

    def test_double_star_middle_matches_zero_directories(self):
        self.assertTrue(ignored("a/**/b\n", "a/b"))
        self.assertTrue(ignored("a/**/b\n", "a/x/y/b"))
        self.assertFalse(ignored("a/**/b\n", "x/a/b"))

    def test_double_star_alone_matches_everything(self):
        self.assertTrue(ignored("**\n", "a/b/c.txt"))

    def test_invalid_double_star_behaves_like_single_star(self):
        self.assertTrue(ignored("src/**.py\n", "src/main.py"))
        self.assertFalse(ignored("src/**.py\n", "src/pkg/main.py"))
        self.assertTrue(ignored("a**b\n", "axb"))

    def test_character_class_range(self):
        self.assertTrue(ignored("file[0-9].txt\n", "file7.txt"))
        self.assertFalse(ignored("file[0-9].txt\n", "filex.txt"))

    def test_character_class_negation_bang_and_caret(self):
        self.assertTrue(ignored("[!a]x\n", "bx"))
        self.assertFalse(ignored("[!a]x\n", "ax"))
        self.assertTrue(ignored("[^a]x\n", "bx"))
        self.assertFalse(ignored("[^a]x\n", "ax"))

    def test_character_class_posix(self):
        self.assertTrue(ignored("[[:alpha:]]x\n", "ax"))
        self.assertFalse(ignored("[[:digit:]]x\n", "ax"))

    def test_character_class_never_matches_slash(self):
        self.assertFalse(ignored("a[/]b\n", "a/b"))
        self.assertFalse(ignored("a[!x]b\n", "a/b"))

    def test_trailing_spaces_are_stripped(self):
        self.assertTrue(ignored("*.log   \n", "a.log"))

    def test_escaped_trailing_space_is_kept(self):
        self.assertTrue(ignored("trail\\ \n", "trail "))
        self.assertFalse(ignored("trail\\ \n", "trail"))

    def test_leading_space_is_literal(self):
        self.assertTrue(ignored(" lead.txt\n", " lead.txt"))
        self.assertFalse(ignored(" lead.txt\n", "lead.txt"))

    def test_last_matching_pattern_wins(self):
        self.assertFalse(ignored("*.log\n!keep.log\n", "keep.log"))
        self.assertTrue(ignored("!keep.log\n*.log\n", "keep.log"))

    def test_negation_cannot_reinclude_under_excluded_directory(self):
        self.assertTrue(
            ignored("build/\n!build/keep.txt\n", "build/keep.txt"))
        self.assertTrue(
            ignored("build\n!build/keep.txt\n", "build/keep.txt"))

    def test_negation_works_when_contents_excluded_instead(self):
        text = "build/*\n!build/keep.txt\n"
        self.assertFalse(ignored(text, "build/keep.txt"))
        self.assertTrue(ignored(text, "build/other.o"))

    def test_reincluding_directory_reincludes_contents(self):
        self.assertFalse(ignored("build/\n!build/\n", "build/keep.txt"))

    def test_whitelist_subdirectory(self):
        text = "build/*\n!build/sub/\n!build/sub/f.txt\n"
        self.assertFalse(ignored(text, "build/sub/f.txt"))
        self.assertTrue(ignored(text, "build/keep.txt"))

    def test_backslash_is_escape_not_separator(self):
        self.assertTrue(ignored("build\\keep.txt\n", "buildkeep.txt"))
        self.assertFalse(ignored("build\\keep.txt\n", "build/keep.txt"))

    def test_bom_and_crlf_are_tolerated_by_git(self):
        self.assertTrue(ignored("\ufeff*.log\n", "a.log"))
        self.assertTrue(ignored("*.log\r\n", "a.log"))
        self.assertFalse(ignored("*.log\r\n!a.log\r\n", "a.log"))

    def test_trailing_tab_is_part_of_pattern(self):
        self.assertFalse(ignored("*.log\t\n", "a.log"))


class ExplainTests(unittest.TestCase):
    def test_deciding_pattern_and_line(self):
        result = explain_path(parse_text("*.tmp\n*.log\n"), "a.log")
        self.assertTrue(result.ignored)
        self.assertEqual(result.deciding.line_no, 2)
        self.assertEqual(result.deciding.display, "*.log")

    def test_blocked_negation_is_explained(self):
        result = explain_path(
            parse_text("build/\n!build/keep.txt\n"), "build/keep.txt")
        self.assertTrue(result.ignored)
        self.assertEqual(result.deciding.line_no, 1)
        self.assertIn("cannot re-include", result.reason)
        self.assertIn("build/*", result.reason)

    def test_no_match(self):
        result = explain_path(parse_text("*.log\n"), "src/main.py")
        self.assertFalse(result.ignored)
        self.assertIsNone(result.deciding)

    def test_dir_only_hint(self):
        result = explain_path(parse_text("build/\n"), "build")
        self.assertFalse(result.ignored)
        self.assertIn("directory-only", result.reason)

    def test_dot_slash_prefix_and_leading_slash_accepted(self):
        parsed = parse_text("*.log\n")
        self.assertTrue(explain_path(parsed, "./a.log").ignored)
        self.assertTrue(explain_path(parsed, "/a.log").ignored)

    def test_parent_directory_component_rejected(self):
        with self.assertRaises(ValueError):
            explain_path(parse_text("*.log\n"), "../a.log")

    def test_to_dict_shape(self):
        data = explain_path(parse_text("*.log\n"), "a.log").to_dict()
        self.assertEqual(data["path"], "a.log")
        self.assertTrue(data["ignored"])
        self.assertEqual(data["deciding_pattern"]["line"], 1)
        self.assertFalse(data["deciding_pattern"]["negated"])


class LintTests(unittest.TestCase):
    def test_dead_negation_parent_excluded(self):
        self.assertIn("dead-negation-parent-excluded",
                      rules("build/\n!build/keep.txt\n"))

    def test_dead_negation_parent_excluded_wildcard(self):
        self.assertIn("dead-negation-parent-excluded",
                      rules("build/\n!build/*.txt\n"))

    def test_live_negation_under_contents_pattern(self):
        self.assertNotIn("dead-negation-parent-excluded",
                         rules("build/*\n!build/keep.txt\n"))

    def test_dead_negation(self):
        self.assertIn("dead-negation", rules("*.tmp\n!keep.log\n"))
        self.assertIn("dead-negation", rules("!keep.log\n"))

    def test_live_negation_not_dead(self):
        self.assertNotIn("dead-negation", rules("*.log\n!keep.log\n"))

    def test_unanchored_negation_against_anchored_pattern_not_dead(self):
        self.assertNotIn("dead-negation",
                         rules("build/keep.log\n!keep.log\n"))

    def test_duplicate_pattern(self):
        self.assertIn("duplicate-pattern", rules("*.log\n*.log\n"))

    def test_duplicate_with_intervening_negation_is_meaningful(self):
        self.assertNotIn("duplicate-pattern",
                         rules("*.log\n!keep.log\n*.log\n"))

    def test_anchored_and_unanchored_are_not_duplicates(self):
        self.assertNotIn("duplicate-pattern", rules("*.log\n/*.log\n"))

    def test_ignores_gitignore(self):
        self.assertIn("ignores-gitignore", rules(".*\n"))

    def test_ignores_gitignore_reincluded(self):
        found = rules("*\n!.gitignore\n")
        self.assertNotIn("ignores-gitignore", found)
        self.assertNotIn("ignores-everything", found)

    def test_ignores_dot_git(self):
        self.assertIn("ignores-dot-git", rules(".git/\n"))
        self.assertNotIn("ignores-dot-git", rules("build/\n"))

    def test_windows_backslash(self):
        self.assertIn("windows-backslash", rules("dist\\output\n"))
        self.assertNotIn("windows-backslash", rules("\\#hash\n"))

    def test_crlf_and_bom_are_info(self):
        findings = lint(parse_text("\ufeff*.log\r\n"))
        by_rule = {f.rule: f for f in findings}
        self.assertEqual(by_rule["bom"].severity, "info")
        self.assertEqual(by_rule["crlf-line-endings"].severity, "info")

    def test_trailing_spaces(self):
        self.assertIn("trailing-spaces", rules("*.log   \n"))
        self.assertNotIn("trailing-spaces", rules("trail\\ \n"))

    def test_trailing_tab(self):
        self.assertIn("trailing-tab", rules("*.log\t\n"))

    def test_anchored_by_slash(self):
        self.assertIn("anchored-by-slash", rules("docs/generated\n"))
        self.assertNotIn("anchored-by-slash", rules("/docs/generated\n"))
        self.assertNotIn("anchored-by-slash", rules("**/docs/generated\n"))
        self.assertNotIn("anchored-by-slash",
                         rules("/docs/*\n!docs/keep.txt\n"))

    def test_invalid_double_star(self):
        self.assertIn("invalid-double-star", rules("src/**.py\n"))
        self.assertNotIn("invalid-double-star", rules("**/*.py\n"))
        self.assertNotIn("invalid-double-star", rules("a/**/b\n"))

    def test_dir_only_looks_like_file(self):
        self.assertIn("dir-only-looks-like-file", rules("*.log/\n"))
        self.assertNotIn("dir-only-looks-like-file", rules("build/\n"))

    def test_whitespace_only_line(self):
        self.assertIn("whitespace-only-line", rules("*.log\n   \n"))
        self.assertNotIn("whitespace-only-line", rules("*.log\n\n"))

    def test_leading_whitespace(self):
        self.assertIn("leading-whitespace", rules(" *.log\n"))
        self.assertNotIn("leading-whitespace", rules("*.log\n"))

    def test_ignores_everything(self):
        self.assertIn("ignores-everything", rules("*\n"))
        self.assertIn("ignores-everything", rules("/**\n"))
        self.assertNotIn("ignores-everything", rules("*\n!src/\n!src/**\n"))

    def test_clean_file_has_no_findings(self):
        text = "# build output\n/build/\n*.log\n!keep.log\n"
        self.assertEqual(lint(parse_text(text)), [])

    def test_findings_sorted_by_line(self):
        findings = lint(parse_text("*.log/\n*.log\n*.log\n"))
        line_numbers = [f.line_no for f in findings]
        self.assertEqual(line_numbers, sorted(line_numbers))


class CliTests(unittest.TestCase):
    def run_cli(self, text, argv):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".gitignore")
            with open(path, "w") as handle:
                handle.write(text)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--file", path] + argv)
            return code, out.getvalue(), err.getvalue()

    def test_lint_clean_exit_0(self):
        code, out, _ = self.run_cli("*.log\n", [])
        self.assertEqual(code, 0)
        self.assertIn("no traps found", out)

    def test_lint_warning_exit_1(self):
        code, out, _ = self.run_cli("build/\n!build/keep.txt\n", [])
        self.assertEqual(code, 1)
        self.assertIn("dead-negation-parent-excluded", out)

    def test_lint_info_only_exit_0(self):
        code, out, _ = self.run_cli("docs/generated\n", [])
        self.assertEqual(code, 0)
        self.assertIn("anchored-by-slash", out)

    def test_explain_ignored_exit_1(self):
        code, out, _ = self.run_cli("*.log\n", ["--explain", "a.log"])
        self.assertEqual(code, 1)
        self.assertIn("verdict: ignored", out)
        self.assertIn("line 1", out)

    def test_explain_not_ignored_exit_0(self):
        code, out, _ = self.run_cli("*.log\n", ["--explain", "a.py"])
        self.assertEqual(code, 0)
        self.assertIn("verdict: not ignored", out)

    def test_missing_file_exit_2(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["--file", "/nonexistent/.gitignore"])
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err.getvalue())

    def test_bad_explain_path_exit_2(self):
        code, _, err = self.run_cli("*.log\n", ["--explain", "../a.log"])
        self.assertEqual(code, 2)
        self.assertIn("relative", err)

    def test_json_lint(self):
        code, out, _ = self.run_cli(
            "build/\n!build/keep.txt\n", ["--format", "json"])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["summary"]["error"], 1)
        rule_ids = [f["rule"] for f in data["findings"]]
        self.assertIn("dead-negation-parent-excluded", rule_ids)

    def test_json_explain(self):
        code, out, _ = self.run_cli(
            "*.log\n", ["--explain", "a.log", "--format", "json"])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertTrue(data["ignored"])
        self.assertEqual(data["deciding_pattern"]["pattern"], "*.log")


if __name__ == "__main__":
    unittest.main()

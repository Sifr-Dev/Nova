"""VS Code extension tests for editors/vscode/.

Validates that every JSON artifact parses, that package.json wires the
Nova language / grammar / snippets / language-configuration together,
and that the TextMate patterns behave on representative Nova tokens
(keywords, types, strings/chars, suffix-free numbers, !{} effects,
comments) when their regexes are applied with Python's ``re``.

Run:  python3 -m unittest discover -s tests -p test_vscode_syntax.py
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VSCODE = ROOT / "editors" / "vscode"
PACKAGE_JSON = VSCODE / "package.json"
GRAMMAR_JSON = VSCODE / "syntaxes" / "nova.tmLanguage.json"
LANG_CONFIG_JSON = VSCODE / "language-configuration.json"
SNIPPETS_JSON = VSCODE / "snippets.json"
SNIPPETS_ALT_JSON = VSCODE / "snippets" / "nova.json"

# Keywords required by the task / GRAMMAR.md reserved-word list.
REQUIRED_KEYWORDS = (
    "fn let mut if else while for match scope spawn select shield "
    "defer return break continue struct enum trait impl pub type const"
).split()

# Closed effect-atom set, GRAMMAR.md section 3.2 (23 atoms).
EFFECT_ATOMS = (
    "alloc panic sync log Suspend ClockRead EnvRead EnvWrite "
    "FsCreate FsDelete FsMetadata FsRead FsWrite IoRead IoWrite "
    "NetConnect NetListen NetRecv NetSend ProcessControl "
    "ProcessSpawn RandomRead ThreadSpawn"
).split()

PRIMITIVE_TYPES = (
    "i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32 f64 char str Bool Unit"
).split()


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def walk_patterns(node):
    """Yield every dict carrying a TextMate ``match``/``begin`` regex."""
    if isinstance(node, dict):
        if "match" in node or "begin" in node:
            yield node
        for value in node.values():
            yield from walk_patterns(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk_patterns(item)


def pattern_source(pattern):
    return pattern.get("match") or pattern.get("begin") or ""


def find_patterns(grammar, name_fragment=None, exact_name=None):
    found = []
    for pattern in walk_patterns(grammar):
        name = pattern.get("name", "")
        if exact_name is not None and name != exact_name:
            continue
        if name_fragment is not None and name_fragment not in name:
            continue
        found.append(pattern)
    return found


def compiled(pattern):
    return re.compile(pattern_source(pattern))


class TestJsonArtifacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.package = load_json(PACKAGE_JSON)
        cls.grammar = load_json(GRAMMAR_JSON)
        cls.lang_config = load_json(LANG_CONFIG_JSON)
        cls.snippets = load_json(SNIPPETS_JSON)

    def test_all_json_files_parse(self):
        for path in (PACKAGE_JSON, GRAMMAR_JSON, LANG_CONFIG_JSON,
                     SNIPPETS_JSON, SNIPPETS_ALT_JSON):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), f"missing {path}")
                self.assertIsInstance(load_json(path), dict)

    def test_package_registers_nova_language(self):
        languages = self.package["contributes"]["languages"]
        self.assertEqual(len(languages), 1)
        language = languages[0]
        self.assertEqual(language["id"], "nova")
        self.assertEqual(language["extensions"], [".nova"])
        config_path = VSCODE / language["configuration"].removeprefix("./")
        self.assertEqual(config_path, LANG_CONFIG_JSON)
        self.assertTrue(config_path.is_file())

    def test_package_grammar_matches_tm_language_file(self):
        grammars = self.package["contributes"]["grammars"]
        self.assertEqual(len(grammars), 1)
        grammar = grammars[0]
        self.assertEqual(grammar["language"], "nova")
        self.assertEqual(grammar["scopeName"], "source.nova")
        grammar_path = VSCODE / grammar["path"].removeprefix("./")
        self.assertEqual(grammar_path, GRAMMAR_JSON)
        self.assertEqual(self.grammar["scopeName"], "source.nova")
        self.assertEqual(self.grammar["name"], "Nova")
        self.assertIn("nova", self.grammar["fileTypes"])

    def test_package_snippets_path_exists(self):
        snippets = self.package["contributes"]["snippets"]
        self.assertEqual(len(snippets), 1)
        self.assertEqual(snippets[0]["language"], "nova")
        path = VSCODE / snippets[0]["path"].removeprefix("./")
        self.assertEqual(path, SNIPPETS_JSON)
        self.assertEqual(load_json(path), self.snippets)
        # Conventional duplicate location must not drift from the root file.
        self.assertEqual(load_json(SNIPPETS_ALT_JSON), self.snippets)

    def test_all_tm_patterns_compile_as_regexes(self):
        patterns = list(walk_patterns(self.grammar))
        self.assertTrue(patterns)
        for pattern in patterns:
            with self.subTest(name=pattern.get("name")):
                re.compile(pattern_source(pattern))


class TestTmLanguagePatterns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grammar = load_json(GRAMMAR_JSON)
        cls.patterns = list(walk_patterns(cls.grammar))

    def keyword_patterns(self):
        return [
            p for p in self.patterns
            if any(tag in p.get("name", "")
                   for tag in ("keyword", "storage"))
        ]

    def test_required_keywords_are_highlighted(self):
        keyword_patterns = self.keyword_patterns()
        self.assertTrue(keyword_patterns)
        for keyword in REQUIRED_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertTrue(
                    any(re.search(pattern_source(p), keyword)
                        for p in keyword_patterns),
                    f"{keyword!r} matched by no keyword/storage pattern")

    def test_keywords_do_not_match_inside_identifiers(self):
        keyword_patterns = self.keyword_patterns()
        for keyword in REQUIRED_KEYWORDS:
            embedded = f"x{keyword}x"
            with self.subTest(keyword=keyword, embedded=embedded):
                self.assertFalse(
                    any(re.search(pattern_source(p), embedded)
                        for p in keyword_patterns))
        # Rejected Model-A spellings (GRAMMAR.md section 9) are not
        # highlighted as Nova keywords.
        for banned in ("async", "await"):
            with self.subTest(banned=banned):
                self.assertFalse(
                    any(re.search(pattern_source(p), banned)
                        for p in keyword_patterns))

    def test_primitive_and_capitalised_types(self):
        builtin = find_patterns(
            self.grammar, exact_name="support.type.builtin.nova")
        self.assertEqual(len(builtin), 1)
        builtin_re = compiled(builtin[0])
        for type_name in PRIMITIVE_TYPES:
            with self.subTest(type=type_name):
                self.assertTrue(builtin_re.search(type_name))
        self.assertIsNone(builtin_re.search("i7"))
        self.assertIsNone(builtin_re.search("isize"))
        self.assertIsNone(builtin_re.search("usize"))

        capitalised = find_patterns(
            self.grammar, exact_name="support.type.nova")
        self.assertEqual(len(capitalised), 1)
        type_re = compiled(capitalised[0])
        for type_name in ("Result", "Option", "Handle", "Chan", "String"):
            with self.subTest(type=type_name):
                self.assertTrue(type_re.search(type_name))

    def test_comments(self):
        line = find_patterns(
            self.grammar, exact_name="comment.line.double-slash.nova")
        self.assertEqual(len(line), 1)
        self.assertTrue(compiled(line[0]).search("// a comment"))
        self.assertIsNone(compiled(line[0]).search("let x = 1;"))

        block = find_patterns(
            self.grammar, exact_name="comment.block.nova")
        self.assertEqual(len(block), 1)
        self.assertEqual(block[0]["begin"], "/\\*")
        self.assertEqual(block[0]["end"], "\\*/")
        self.assertTrue(re.search(block[0]["begin"], "/* note */"))

    def test_strings_chars_and_byte_strings(self):
        strings = find_patterns(
            self.grammar, exact_name="string.quoted.double.nova")
        self.assertEqual(len(strings), 1)
        self.assertEqual(strings[0]["begin"], '"')
        self.assertTrue(re.search(strings[0]["begin"], '"hello {name}"'))

        self.assertTrue(find_patterns(
            self.grammar, exact_name="string.quoted.byte.nova"))
        byte_re = re.compile(
            pattern_source(find_patterns(
                self.grammar, exact_name="string.quoted.byte.nova")[0]))
        self.assertTrue(byte_re.search('b"raw {bytes}"'))

        escapes = find_patterns(
            self.grammar, exact_name="constant.character.escape.nova")
        self.assertTrue(escapes)
        for sample in (r"\n", r"\\", r"\x41", r"\u{1F600}"):
            with self.subTest(escape=sample):
                self.assertTrue(
                    any(compiled(p).search(sample) for p in escapes))

        interpolations = [
            p for p in find_patterns(self.grammar, "interpolation")
            if "begin" in p
        ]
        self.assertTrue(interpolations)
        self.assertTrue(compiled(interpolations[0]).search("{name}"))

        chars = find_patterns(
            self.grammar, exact_name="constant.character.nova")
        self.assertEqual(len(chars), 1)
        char_re = compiled(chars[0])
        for sample in ("'a'", r"'\n'", r"'\x41'", r"'\\'", r"'\u{1F600}'"):
            with self.subTest(char=sample):
                self.assertTrue(char_re.search(sample), sample)
        self.assertIsNone(char_re.search("'ab'"))
        self.assertIsNone(char_re.search("'a"))
        # Strict escape set (GRAMMAR.md section 2.3): \q and \' are invalid.
        self.assertIsNone(char_re.search(r"'\q'"))
        self.assertIsNone(char_re.search(r"'\''"))

    def test_numbers_have_no_suffixes(self):
        by_name = {}
        for pattern in find_patterns(self.grammar, "constant.numeric"):
            by_name[pattern["name"]] = compiled(pattern)
        self.assertEqual(
            set(by_name),
            {
                "constant.numeric.hex.nova",
                "constant.numeric.octal.nova",
                "constant.numeric.binary.nova",
                "constant.numeric.float.nova",
                "constant.numeric.integer.nova",
            })

        positive = {
            "constant.numeric.hex.nova": ("0xDEAD_BEEF", "0xFF"),
            "constant.numeric.octal.nova": ("0o777",),
            "constant.numeric.binary.nova": ("0b1010_0101",),
            "constant.numeric.float.nova": ("3.14", "1.5e-3", "2.0E+10"),
            "constant.numeric.integer.nova": ("42", "1_000_000", "1..10"),
        }
        for name, samples in positive.items():
            for sample in samples:
                with self.subTest(pattern=name, sample=sample):
                    self.assertTrue(by_name[name].search(sample), sample)

        # No literal suffixes (GRAMMAR.md section 2.3): a suffixed
        # literal must not match as a number at all.
        for sample in ("255u8", "42i64", "3.14f64", "10usize"):
            with self.subTest(suffixed=sample):
                for regex in by_name.values():
                    self.assertIsNone(regex.search(sample), sample)
        self.assertIsNone(by_name["constant.numeric.integer.nova"]
                          .search("1_"))
        self.assertIsNone(by_name["constant.numeric.integer.nova"]
                          .search("_1"))

    def test_effect_set_pattern_and_closed_atoms(self):
        effects = find_patterns(
            self.grammar, exact_name="meta.effect-set.nova")
        self.assertEqual(len(effects), 1)
        effect = effects[0]
        begin_re = re.compile(effect["begin"])
        self.assertTrue(begin_re.search("!{IoWrite}"))
        self.assertTrue(begin_re.search("!{}"))
        # Logical-not / inequality are not effect sets.
        self.assertIsNone(begin_re.search("a != b"))
        self.assertIsNone(begin_re.search("!flag"))

        atoms = find_patterns(
            self.grammar, exact_name="support.constant.effect.nova")
        self.assertEqual(len(atoms), 1)
        atom_re = compiled(atoms[0])
        for atom in EFFECT_ATOMS:
            with self.subTest(atom=atom):
                self.assertTrue(atom_re.search(f"!{{{atom}}}"))
        # Closed set: coarse/rejected spellings are not effect atoms.
        for rejected in ("io", "fs", "net", "async", "spawn"):
            with self.subTest(rejected=rejected):
                self.assertIsNone(atom_re.search(rejected))

    def test_function_and_type_declaration_names(self):
        functions = find_patterns(
            self.grammar, exact_name="meta.function.declaration.nova")
        self.assertEqual(len(functions), 1)
        match = compiled(functions[0]).search("fn fetch_pair(")
        self.assertIsNotNone(match)
        captures = functions[0]["captures"]
        self.assertEqual(captures["1"]["name"],
                         "keyword.declaration.function.nova")
        self.assertEqual(captures["3"]["name"], "entity.name.function.nova")
        self.assertEqual(match.group(3), "fetch_pair")

        types = find_patterns(
            self.grammar, exact_name="meta.type.declaration.nova")
        self.assertEqual(len(types), 1)
        match = compiled(types[0]).search("struct Shape {")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(3), "Shape")


class TestLanguageConfiguration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_json(LANG_CONFIG_JSON)

    def test_comments(self):
        self.assertEqual(self.config["comments"]["lineComment"], "//")
        self.assertEqual(self.config["comments"]["blockComment"],
                         ["/*", "*/"])

    def test_brackets_and_auto_closing_pairs(self):
        self.assertEqual(
            {tuple(pair) for pair in self.config["brackets"]},
            {("{", "}"), ("[", "]"), ("(", ")")})
        openers = {pair["open"] for pair in self.config["autoClosingPairs"]}
        self.assertTrue({"{", "[", "(", '"', "'"}.issubset(openers))

    def test_word_and_indent_patterns_compile(self):
        re.compile(self.config["wordPattern"])
        rules = self.config["indentationRules"]
        self.assertTrue(re.search(rules["increaseIndentPattern"],
                                  "fn main() {"))
        self.assertTrue(re.search(rules["decreaseIndentPattern"], "}"))


class TestSnippets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snippets = load_json(SNIPPETS_JSON)

    def test_required_snippet_prefixes(self):
        prefixes = {entry["prefix"] for entry in self.snippets.values()}
        self.assertEqual(prefixes, {"fn", "scope", "spawn", "match"})

    def test_snippet_bodies_are_grammar_shaped(self):
        expected_fragments = {
            "fn": ("fn ", "!{"),
            "scope": ("scope {",),
            "spawn": ("spawn {", "Handle<", "};"),
            "match": ("match ", "=>", ","),
        }
        grammar = load_json(GRAMMAR_JSON)
        keyword_sources = [
            pattern_source(p) for p in walk_patterns(grammar)
            if any(tag in p.get("name", "")
                   for tag in ("keyword", "storage"))
        ]
        for entry in self.snippets.values():
            with self.subTest(prefix=entry["prefix"]):
                self.assertIsInstance(entry["body"], list)
                self.assertTrue(entry["body"])
                self.assertTrue(all(isinstance(line, str)
                                    for line in entry["body"]))
                self.assertTrue(entry["description"])
                joined = "\n".join(entry["body"])
                for fragment in expected_fragments[entry["prefix"]]:
                    self.assertIn(fragment, joined)
                # The snippet's head keyword is highlighted by the grammar.
                head = joined.split()[0].removeprefix("pub ").strip()
                if not head:
                    head = joined.split()[1]
                self.assertTrue(
                    any(re.search(src, head) for src in keyword_sources),
                    f"head {head!r} of {entry['prefix']!r} snippet")

    def test_spawn_snippet_is_a_let_statement(self):
        spawn = next(entry for entry in self.snippets.values()
                     if entry["prefix"] == "spawn")
        joined = "\n".join(spawn["body"])
        self.assertTrue(joined.startswith("let "))
        self.assertTrue(joined.endswith("};"))


if __name__ == "__main__":
    unittest.main()

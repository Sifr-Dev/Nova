//! Unicode 17.0.0 table tests.
//!
//! The segment table below is exhaustive for Unicode 17 additions: it
//! partitions *every* codepoint whose first appearance is 17.0
//! (`Present_In = 17.0` in Perl's Unicode::UCD 17.0.0 database, the
//! generator's source) into maximal consecutive runs sharing the same
//! (XID_Start, XID_Continue) classification. The generator
//! (`gen_unicode17_tables.pl`) refuses to run on any UCD version other
//! than 17.0.0, matching the SPEC-0001 pin exactly (python3 on this host
//! is 16.0.0 and was not used). Curated NFC vectors were cross-checked
//! against both Perl `Unicode::Normalize` and Node/ICU (Unicode 17.0).

use nova_lexer::unicode17_tables::*;
use nova_lexer::*;

/// (lo, hi, strict XID_Start, XID_Continue) for every codepoint first
/// present in Unicode 17.0, generated from Perl Unicode::UCD 17.0.0
/// `Present_In` + `XID_Start`/`XID_Continue` properties.
static NEW_IN_17: &[(u32, u32, bool, bool)] = &[
    (0x088F, 0x088F, true, true),
    (0x0C5C, 0x0C5C, true, true),
    (0x0CDC, 0x0CDC, true, true),
    (0x1ACF, 0x1ADD, false, true),
    (0x1AE0, 0x1AEB, false, true),
    (0x20C1, 0x20C1, false, false),
    (0x2B96, 0x2B96, false, false),
    (0xA7CE, 0xA7CF, true, true),
    (0xA7D2, 0xA7D2, true, true),
    (0xA7D4, 0xA7D4, true, true),
    (0xA7F1, 0xA7F1, true, true),
    (0xFBC3, 0xFBD2, false, false),
    (0xFD90, 0xFD91, false, false),
    (0xFDC8, 0xFDCE, false, false),
    (0x10940, 0x10959, true, true),
    (0x10EC5, 0x10EC7, true, true),
    (0x10ED0, 0x10ED8, false, false),
    (0x10EFA, 0x10EFB, false, true),
    (0x11B60, 0x11B67, false, true),
    (0x11DB0, 0x11DDB, true, true),
    (0x11DE0, 0x11DE9, false, true),
    (0x16EA0, 0x16EB8, true, true),
    (0x16EBB, 0x16ED3, true, true),
    (0x16FF2, 0x16FF6, true, true),
    (0x187F8, 0x187FF, true, true),
    (0x18D09, 0x18D1E, true, true),
    (0x18D80, 0x18DF2, true, true),
    (0x1CCFA, 0x1CCFC, false, false),
    (0x1CEBA, 0x1CED0, false, false),
    (0x1CEE0, 0x1CEF0, false, false),
    (0x1E6C0, 0x1E6DE, true, true),
    (0x1E6E0, 0x1E6E2, true, true),
    (0x1E6E3, 0x1E6E3, false, true),
    (0x1E6E4, 0x1E6E5, true, true),
    (0x1E6E6, 0x1E6E6, false, true),
    (0x1E6E7, 0x1E6ED, true, true),
    (0x1E6EE, 0x1E6EF, false, true),
    (0x1E6F0, 0x1E6F4, true, true),
    (0x1E6F5, 0x1E6F5, false, true),
    (0x1E6FE, 0x1E6FF, true, true),
    (0x1F6D8, 0x1F6D8, false, false),
    (0x1F777, 0x1F77A, false, false),
    (0x1F8D0, 0x1F8D8, false, false),
    (0x1FA54, 0x1FA57, false, false),
    (0x1FA8A, 0x1FA8A, false, false),
    (0x1FA8E, 0x1FA8E, false, false),
    (0x1FAC8, 0x1FAC8, false, false),
    (0x1FACD, 0x1FACD, false, false),
    (0x1FAEA, 0x1FAEA, false, false),
    (0x1FAEF, 0x1FAEF, false, false),
    (0x1FBFA, 0x1FBFA, false, false),
    (0x2B73A, 0x2B73F, true, true),
    (0x2CEA2, 0x2CEAD, true, true),
    (0x323B0, 0x33479, true, true),
];

fn code_of(src: &str) -> LexCode {
    lex_str(src).unwrap_err().code
}

#[test]
fn unicode_version_pin_matches_tables() {
    assert_eq!(UNICODE_VERSION, "17.0.0");
    assert_eq!(UNICODE_TABLE_VERSION, UNICODE_VERSION);
    // Exact generated-table sizes for Unicode 17.0.0 (Perl UCD). Any
    // accidental regeneration under a different Unicode version, or a
    // truncated table, trips these.
    assert_eq!(XID_START_RANGES.len(), 691);
    assert_eq!(XID_START_CODEPOINT_COUNT, 145_893);
    assert_eq!(XID_CONTINUE_RANGES.len(), 806);
    assert_eq!(XID_CONTINUE_CODEPOINT_COUNT, 149_221);
    assert_eq!(CCC_CODEPOINT_COUNT, 968);
    assert_eq!(CANONICAL_DECOMPOSITIONS.len(), 2081);
    assert_eq!(COMPOSITION_PAIRS.len(), 961);
}

#[test]
fn ranges_sorted_disjoint_and_counts_consistent() {
    for ranges in [XID_START_RANGES, XID_CONTINUE_RANGES] {
        let mut total = 0u32;
        let mut prev_hi: Option<u32> = None;
        for &(lo, hi) in ranges {
            assert!(lo <= hi, "empty range {lo:X}..{hi:X}");
            if let Some(prev) = prev_hi {
                assert!(prev < lo, "ranges overlap/out of order at {lo:04X}");
            }
            total += hi - lo + 1;
            prev_hi = Some(hi);
        }
        let expected = if ranges.len() == XID_START_RANGES.len() {
            XID_START_CODEPOINT_COUNT
        } else {
            XID_CONTINUE_CODEPOINT_COUNT
        };
        assert_eq!(total, expected);
    }
    let mut prev_hi = None;
    for &(lo, hi, value) in CCC_RANGES {
        assert!(lo <= hi && value != 0);
        if let Some(prev) = prev_hi {
            assert!(prev < lo, "ccc ranges overlap at {lo:04X}");
        }
        for cp in [lo, hi] {
            assert_eq!(canonical_combining_class(char::from_u32(cp).unwrap()), value);
        }
        prev_hi = Some(hi);
    }
    // Decomposition and composition tables are sorted for binary search.
    assert!(CANONICAL_DECOMPOSITIONS.windows(2).all(|w| w[0].0 < w[1].0));
    assert!(COMPOSITION_PAIRS.windows(2).all(|w| (w[0].0, w[0].1) < (w[1].0, w[1].1)));
}

#[test]
fn every_new_in_17_codepoint_classified() {
    // Exhaustive over Present_In = 17.0: 4,647 XID_Start + 52
    // continue-only + the non-XID additions.
    let mut total = 0usize;
    let (mut n_start, mut n_cont_only, mut n_neither) = (0usize, 0usize, 0usize);
    for &(lo, hi, start, cont) in NEW_IN_17 {
        for cp in lo..=hi {
            let c = char::from_u32(cp).unwrap();
            assert_eq!(is_xid_start_strict(c), start, "XID_Start U+{cp:04X}");
            assert_eq!(is_xid_continue(c), cont, "XID_Continue U+{cp:04X}");
            total += 1;
            match (start, cont) {
                (true, _) => n_start += 1,
                (false, true) => n_cont_only += 1,
                (false, false) => n_neither += 1,
            }
        }
    }
    assert_eq!((n_start, n_cont_only, n_neither), (4647, 52, 104));
    // 4,803 codepoints are new in 17.0 in total: 4,647 XID_Start + 52
    // XID_Continue-only (4,699 XID-relevant) plus 104 non-XID additions.
    assert_eq!(total, 4803, "segment table must partition all 17.0 additions");
}

#[test]
fn strict_xid_start_subset_of_continue() {
    for &(lo, hi) in XID_START_RANGES {
        for cp in lo..=hi {
            let c = char::from_u32(cp).unwrap();
            assert!(is_xid_continue(c), "U+{cp:04X} start but not continue");
            assert!(is_xid_start(c), "U+{cp:04X}");
        }
    }
}

#[test]
fn underscore_is_nova_extension_not_strict_xid() {
    assert!(!is_xid_start_strict('_')); // strict Unicode XID_Start
    assert!(is_xid_start('_')); // Nova identifier-start adds '_'
    assert!(is_xid_continue('_')); // '_' is in strict XID_Continue
    assert_eq!(
        lex_str("_").unwrap().significant()[0].kind,
        TokenKind::Ident("_".to_string())
    );
    assert_eq!(
        lex_str("_x1").unwrap().significant()[0].kind,
        TokenKind::Ident("_x1".to_string())
    );
}

/// Representatives of every Unicode 17 addition block/script that feeds
/// XID_Start, with the script/block they came from.
#[test]
fn unicode17_xid_start_representatives_lex_as_identifiers() {
    let reps: &[(u32, &str)] = &[
        (0x088F, "Arabic Extended-B"),
        (0x10EC5, "Arabic Extended-C"),
        (0x0C5C, "Telugu archaic SHRII"),
        (0x0CDC, "Kannada archaic SHRII"),
        (0xA7CE, "Latin Extended-D"),
        (0x10940, "Sidetic (new script)"),
        (0x11DB0, "Tolong Siki (new script)"),
        (0x16EA0, "Beria Erfe (new script)"),
        (0x16FF2, "Ideographic Symbols and Punctuation"),
        (0x187F8, "Tangut"),
        (0x18D09, "Tangut Supplement"),
        (0x18D80, "Tangut Components Supplement"),
        (0x1E6C0, "Tai Yo (new script)"),
        (0x2B73A, "CJK Extension C"),
        (0x2CEA2, "CJK Extension E"),
        (0x323B0, "CJK Extension J"),
    ];
    for &(cp, what) in reps {
        let c = char::from_u32(cp).unwrap();
        assert!(is_xid_start_strict(c), "{what} U+{cp:04X} should be XID_Start");
        assert!(is_xid_continue(c), "{what} U+{cp:04X}");
        let s = c.to_string();
        assert_eq!(
            lex_str(&s).unwrap().significant()[0].kind,
            TokenKind::Ident(s.clone()),
            "{what} U+{cp:04X} should lex as an identifier"
        );
        // Letter + letter stays one identifier.
        let s2 = format!("{c}x");
        assert_eq!(
            lex_str(&s2).unwrap().significant()[0].kind,
            TokenKind::Ident(s2),
            "{what}"
        );
    }
}

/// Continue-only Unicode 17 additions: combining marks and digits.
#[test]
fn unicode17_continue_only_representatives() {
    let reps: &[(u32, &str)] = &[
        (0x1ACF, "Combining Diacritical Marks Extended (Inherited)"),
        (0x11B60, "Sharada Supplement vowel sign"),
        (0x10EFA, "Arabic Extended-C"),
        (0x11DE0, "Tolong Siki digit zero (Nd)"),
        (0x1E6E3, "Tai Yo sign"),
    ];
    for &(cp, what) in reps {
        let c = char::from_u32(cp).unwrap();
        assert!(!is_xid_start_strict(c), "{what} U+{cp:04X} must not start");
        assert!(is_xid_continue(c), "{what} U+{cp:04X} must continue");
        // Cannot start an identifier: LEX002 at the punctuator fallthrough.
        assert_eq!(code_of(&c.to_string()), LexCode::IllegalCharacter, "{what}");
        // Can continue one (all are NFC-stable after 'a').
        let s = format!("a{c}");
        assert_eq!(
            lex_str(&s).unwrap().significant()[0].kind,
            TokenKind::Ident(s),
            "{what}"
        );
    }
}

#[test]
fn xid_rejections_that_placeholder_got_wrong() {
    // U+00B2 SUPERSCRIPT TWO (No): Rust is_alphanumeric() accepted it as a
    // continue char in the placeholder; strict XID_Continue excludes No.
    assert!(!is_xid_continue('\u{00B2}'));
    assert_eq!(code_of("a\u{00B2}"), LexCode::IllegalCharacter);
    // Combining acute alone: Other_Alphabetic handling in the placeholder
    // over-accepted marks at identifier start.
    assert!(!is_xid_start_strict('\u{0301}'));
    assert_eq!(code_of("\u{0301}"), LexCode::IllegalCharacter);
    // Non-XID Unicode 17 additions (symbols) are neither start nor continue.
    assert!(!is_xid_start_strict('\u{1F6D8}'));
    assert!(!is_xid_continue('\u{1F6D8}'));
    assert_eq!(code_of("\u{1F6D8}"), LexCode::IllegalCharacter);
}

/// NFC cases cross-checked against Perl Unicode::Normalize (17.0.0) and
/// Node ICU `normalize('NFC')` (Unicode 17.0): they agree on every case.
#[test]
fn nfc_curated_vectors() {
    let cases: &[(&str, &str)] = &[
        ("e\u{0301}", "\u{00E9}"),
        // Canonical ordering: cedilla (202) sorts before acute (230);
        // the acute is not blocked (202 < 230) and composes with 'a'
        // across the cedilla -- the classic non-blocking example.
        ("a\u{0301}\u{0327}", "\u{00E1}\u{0327}"),
        ("a\u{0327}\u{0301}", "\u{00E1}\u{0327}"),
        // Second-order composition: A + ring -> U+00C5, then + acute
        // is unblocked because the ring composed away.
        ("A\u{030A}\u{0301}", "\u{01FA}"),
        ("o\u{0302}\u{0301}", "\u{1ED1}"),
        // Equal-class second mark cannot compose across the first result.
        ("A\u{0301}\u{0300}", "\u{00C1}\u{0300}"),
        // Leading marks reorder among themselves.
        ("\u{0301}\u{0327}", "\u{0327}\u{0301}"),
        // Hangul algorithmic composition, incl. blocking by a mark.
        ("\u{1100}\u{1161}", "\u{AC00}"),
        ("\u{1100}\u{1161}\u{11A8}", "\u{AC01}"),
        ("\u{AC00}\u{11A8}", "\u{AC01}"),
        ("\u{1100}\u{0301}\u{1161}", "\u{1100}\u{0301}\u{1161}"),
        ("\u{AC01}", "\u{AC01}"),
        // Singleton decompositions compose to their canonical target.
        ("\u{212B}", "\u{00C5}"), // ANGSTROM -> A-ring
        ("\u{2126}", "\u{03A9}"), // OHM -> Omega
        // Full composition exclusions never compose.
        ("\u{0958}", "\u{0915}\u{093C}"),
        ("\u{0915}\u{093C}", "\u{0915}\u{093C}"),
        ("\u{0F73}", "\u{0F71}\u{0F72}"),
        ("\u{0F71}\u{0F72}", "\u{0F71}\u{0F72}"),
        // Recursive (multi-step) canonical decomposition.
        ("\u{03B1}\u{0300}\u{0345}", "\u{1FB2}"),
        ("\u{1FB2}", "\u{1FB2}"),
        ("\u{0391}\u{0345}", "\u{1FBC}"),
        // ccc == 0 + ccc == 0 Indic composition pair.
        ("\u{09C7}\u{09BE}", "\u{09CB}"),
        // Compatibility decompositions are NOT applied (not NFKC):
        // U+00BC VULGAR FRACTION ONE QUARTER stays as-is.
        ("\u{00BC}", "\u{00BC}"),
    ];
    for (input, expected) in cases {
        assert_eq!(&nfc(input), expected, "nfc({input:04X?})");
        assert!(is_nfc(expected), "expected form must be NFC: {expected:04X?}");
        assert_eq!(nfc(expected), *expected, "nfc must be idempotent");
    }
    // Canonical equivalence: both orderings of the reorder example agree.
    assert_eq!(nfc("a\u{0301}\u{0327}"), nfc("a\u{0327}\u{0301}"));
    assert_eq!(nfc_identity("e\u{0301}"), "\u{00E9}");
    // Legacy alias names now compute the real NFC.
    assert_eq!(nfc_placeholder("e\u{0301}"), "\u{00E9}");
    assert!(!is_nfc_placeholder("e\u{0301}"));
    assert!(is_combining_mark_placeholder('\u{0301}'));
    assert!(!is_combining_mark_placeholder('a'));
}

#[test]
fn nfc_identifier_rejections_beyond_latin() {
    // Ohm sign is XID_Start but not NFC (decomposes to Omega).
    assert_eq!(code_of("\u{2126}"), LexCode::IdentifierNotNfc);
    // Excluded composite U+0958 is XID_Start but not NFC.
    assert_eq!(code_of("\u{0958}"), LexCode::IdentifierNotNfc);
    // Its decomposed spelling *is* NFC and lexes.
    assert!(lex_str("\u{0915}\u{093C}").is_ok());
    // Decomposed Hangul jamo are XID but not NFC; the syllable is.
    assert_eq!(code_of("\u{1100}\u{1161}"), LexCode::IdentifierNotNfc);
    assert!(lex_str("\u{AC00}").is_ok());
    // A decomposed Latin sequence after a Unicode-17 start still fails.
    assert_eq!(code_of("\u{1E6C0}e\u{0301}"), LexCode::IdentifierNotNfc);
    assert!(lex_str("\u{1E6C0}\u{00E9}").is_ok());
}

#[test]
fn every_composition_pair_round_trips_through_nfc() {
    for &(a, b, composite) in COMPOSITION_PAIRS {
        let (ca, cb, cc) = (
            char::from_u32(a).unwrap(),
            char::from_u32(b).unwrap(),
            char::from_u32(composite).unwrap(),
        );
        assert_eq!(compose_pair(ca, cb), Some(cc), "pair U+{a:04X} U+{b:04X}");
        let pair: String = [ca, cb].iter().collect();
        assert_eq!(nfc(&pair), cc.to_string(), "nfc(pair) U+{a:04X} U+{b:04X}");
        assert_eq!(nfc(&cc.to_string()), cc.to_string());
    }
}

#[test]
fn every_canonical_decomposition_is_nfc_consistent() {
    for &(cp, first, second) in CANONICAL_DECOMPOSITIONS {
        let c = char::from_u32(cp).unwrap();
        let mut seq = char::from_u32(first).unwrap().to_string();
        if second != 0 {
            seq.push(char::from_u32(second).unwrap());
        }
        assert_eq!(nfc(&c.to_string()), nfc(&seq), "U+{cp:04X}");
        let composed = nfc(&c.to_string());
        assert!(is_nfc(&composed), "nfc(U+{cp:04X}) must itself be NFC");
    }
}

#[test]
fn hangul_all_syllables_round_trip() {
    // Formula written out in the test (Unicode Hangul decomposition).
    for cp in 0xAC00..=0xD7A3u32 {
        let s_index = cp - 0xAC00;
        let l = char::from_u32(0x1100 + s_index / 588).unwrap();
        let v = char::from_u32(0x1161 + (s_index % 588) / 28).unwrap();
        let t_index = s_index % 28;
        let mut jamo: String = [l, v].iter().collect();
        if t_index != 0 {
            jamo.push(char::from_u32(0x11A7 + t_index).unwrap());
        }
        let syllable = char::from_u32(cp).unwrap();
        assert_eq!(nfc(&jamo), syllable.to_string(), "U+{cp:04X}");
        assert_eq!(nfc(&syllable.to_string()), syllable.to_string());
    }
}

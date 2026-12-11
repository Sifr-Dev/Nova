#!/usr/bin/env perl
# Generate unicode17_tables.rs from the locally installed Unicode 17.0.0
# database (Perl Unicode::UCD). Refuses to run on any other Unicode version:
# the Nova pin (SPEC-0001) is exactly "17.0.0", and this host's Perl is the
# best local source for it (checked 2026-12-11: Perl UnicodeVersion() =
# 17.0.0, Node ICU unicode = 17.0, while python3 unicodedata is 16.0.0 and
# is therefore NOT used as a data source -- only as a delta reference).
#
# Usage:
#   perl src/lexer/gen_unicode17_tables.pl src/lexer/unicode17_tables.rs
# (with no argument, writes to stdout)
#
# Sources inside UCD (all Unicode 17.0.0):
#   XID_Start / XID_Continue   prop_invmap (DerivedCoreProperties)
#   Canonical_Combining_Class  prop_invmap
#   Full_Composition_Exclusion prop_invmap
#   Decomposition_Mapping      prop_invmap intervals, resolved per codepoint
#                              through charinfo()->{decomposition} (one-step;
#                              "<...>" tagged compatibility mappings dropped,
#                              Hangul syllables dropped -- algorithmic)
# Composition table is derived by the Unicode rule (canonical decomposition
# of length 2, not a full composition exclusion, first component is a starter
# (ccc == 0)) and then empirically cross-checked against
# Unicode::Normalize::NFC for every length-2 canonical decomposition.
# XID ranges are cross-checked against the \p{XID_Start} / \p{XID_Continue}
# regex properties at every range boundary.
use strict;
use warnings;
use Unicode::UCD qw(prop_invmap charinfo);
use Unicode::Normalize qw(NFC);

my $version = Unicode::UCD::UnicodeVersion();
die "FATAL: Unicode::UCD reports version $version, need exactly 17.0.0\n"
    unless $version eq '17.0.0';

# --- helpers ---------------------------------------------------------------
sub intervals {    # prop_invmap -> list of [lo, hi_inclusive, value]
    my ($prop) = @_;
    my ($ranges, $map) = prop_invmap($prop);
    my @out;
    for my $i (0 .. $#$ranges - 1) {
        push @out, [$ranges->[$i], $ranges->[$i + 1] - 1, $map->[$i]];
    }
    return @out;
}

sub in_ranges {    # binary search over disjoint sorted [lo,hi] intervals
    my ($ivs, $cp) = @_;
    my ($lo, $hi) = (0, $#$ivs);
    while ($lo <= $hi) {
        my $mid = int(($lo + $hi) / 2);
        if ($cp < $ivs->[$mid][0]) { $hi = $mid - 1 }
        elsif ($cp > $ivs->[$mid][1]) { $lo = $mid + 1 }
        else { return $ivs->[$mid] }
    }
    return undef;
}

sub cp_str { sprintf '0x%04X', $_[0] }

# --- XID -------------------------------------------------------------------
my @xid_start = map { [$_->[0], $_->[1]] }
    grep { $_->[2] eq 'Y' } intervals('XID_Start');
my @xid_cont = map { [$_->[0], $_->[1]] }
    grep { $_->[2] eq 'Y' } intervals('XID_Continue');

for my $t ([\@xid_start, 'XID_Start'], [\@xid_cont, 'XID_Continue']) {
    my ($ivs, $name) = @$t;
    for my $iv (@$ivs) {
        for my $cp ($iv->[0] - 1, $iv->[0], $iv->[1], $iv->[1] + 1) {
            next if $cp < 0 || $cp > 0x10FFFF;
            next if $cp >= 0xD800 && $cp <= 0xDFFF;    # not a scalar
            my $expect = ($cp >= $iv->[0] && $cp <= $iv->[1]) ? 1 : 0;
            my $got = (chr($cp) =~ /\p{$name}/) ? 1 : 0;
            die "XID cross-check mismatch $name U+" . cp_str($cp)
                . ": table=$expect regex=$got\n"
                unless $got == $expect;
        }
    }
}

# --- Canonical combining class ---------------------------------------------
my @ccc = map { [$_->[0], $_->[1], 0 + $_->[2]] }
    grep { $_->[2] ne '0' && $_->[2] ne '' } intervals('Canonical_Combining_Class');
my %ccc_of;
for my $iv (@ccc) { $ccc_of{$_} = $iv->[2] for $iv->[0] .. $iv->[1] }
sub ccc { my ($cp) = @_; return $ccc_of{$cp} // 0 }

for my $iv (@ccc) {
    for my $cp ($iv->[0], $iv->[1]) {
        my $info = charinfo($cp);
        my $got = $info ? ($info->{combining} // 0) : 0;
        die "CCC cross-check mismatch U+" . cp_str($cp) . ": table=$iv->[2] charinfo=$got\n"
            unless $got == $iv->[2];
    }
}

# --- Full composition exclusions -------------------------------------------
my %fce;
for my $iv (grep { $_->[2] eq 'Y' } intervals('Full_Composition_Exclusion')) {
    $fce{$_} = 1 for $iv->[0] .. $iv->[1];
}

# --- Canonical decompositions (one-step, non-Hangul) ------------------------
my @decomp;    # [cp, first, second_or_0]
for my $iv (intervals('Decomposition_Mapping')) {
    my $v = $iv->[2];
    next if !ref($v) && ($v eq '0' || $v eq '');
    for my $cp ($iv->[0] .. $iv->[1]) {
        next if $cp >= 0xAC00 && $cp <= 0xD7A3;    # Hangul: algorithmic
        my $info = charinfo($cp) or next;
        my $dec = $info->{decomposition} // '';
        next if $dec eq '';
        next if $dec =~ /^</;                      # compatibility mapping
        my @parts = map { hex } split / /, $dec;
        die "unexpected canonical decomposition length for U+" . cp_str($cp) . ": $dec\n"
            unless @parts == 1 || @parts == 2;
        # 0 is used as the "no second component" sentinel in the Rust table,
        # so no real component may be U+0000 (asserted, not assumed).
        die "U+0000 component in decomposition of U+" . cp_str($cp) . "\n"
            if grep { $_ == 0 } @parts;
        push @decomp, [$cp, $parts[0], @parts == 2 ? $parts[1] : 0];
    }
}
@decomp = sort { $a->[0] <=> $b->[0] } @decomp;

# --- Composition table -------------------------------------------------------
# Rule (Unicode Standard, Canonical Composition / DerivedComposition):
# canonical decomposition of exactly 2 chars, char is not a full composition
# exclusion, and the first component is a starter (ccc == 0). Hangul pairs
# are algorithmic in Rust and are not listed.
my @composition;    # [first, second, composite]
my %pair_seen;
for my $d (@decomp) {
    my ($cp, $a, $b) = @$d;
    next if $b == 0;
    my $rule = (!$fce{$cp} && ccc($a) == 0) ? 1 : 0;
    my $empirical = (NFC(chr($a) . chr($b)) eq chr($cp)) ? 1 : 0;
    die "composition rule/empirical mismatch for U+" . cp_str($cp)
        . " = U+" . cp_str($a) . " U+" . cp_str($b) . "\n"
        unless $rule == $empirical;
    next unless $rule;
    die "duplicate composition pair U+" . cp_str($a) . " U+" . cp_str($b) . "\n"
        if $pair_seen{"$a,$b"}++;
    push @composition, [$a, $b, $cp];
}
@composition = sort { $a->[0] <=> $b->[0] || $a->[1] <=> $b->[1] } @composition;

# --- emit Rust ---------------------------------------------------------------
my $out = *STDOUT;
if (@ARGV) { open $out, '>', $ARGV[0] or die "cannot write $ARGV[0]: $!" }

my $xid_start_count = 0; $xid_start_count += $_->[1] - $_->[0] + 1 for @xid_start;
my $xid_cont_count  = 0; $xid_cont_count  += $_->[1] - $_->[0] + 1 for @xid_cont;
my $ccc_count       = 0; $ccc_count       += $_->[1] - $_->[0] + 1 for @ccc;

print $out <<"HEADER";
//! Generated Unicode $version tables for the Nova lexer. DO NOT EDIT by hand.
//!
//! Generated by `gen_unicode17_tables.pl` (in this directory) from Perl's
//! Unicode::UCD database, UnicodeVersion() = $version (exactly the pin in
//! spec/SPEC-0001.md), running under Perl $^V.
//! Regenerate with:
//!   perl src/lexer/gen_unicode17_tables.pl src/lexer/unicode17_tables.rs
//!
//! Contents: XID_Start / XID_Continue ranges (DerivedCoreProperties),
//! Canonical_Combining_Class ranges (ccc != 0 only), one-step canonical
//! decompositions (compatibility mappings and Hangul syllables excluded;
//! Hangul is algorithmic), and the primary composition pair table.
//! The generator cross-checks XID ranges against the Perl
//! XID_Start / XID_Continue regex properties at every range boundary
//! and the composition rule against
//! Unicode::Normalize::NFC for every length-2 canonical decomposition.

HEADER

sub emit_ranges {
    my ($name, $ivs) = @_;
    print $out "/// Inclusive codepoint ranges, sorted and disjoint.\n";
    print $out "pub const $name: &[(u32, u32)] = &[\n";
    my $i = 0;
    while ($i < @$ivs) {
        my $line = '    ';
        for (1 .. 8) {
            last if $i >= @$ivs;
            $line .= sprintf '(%s, %s), ', cp_str($ivs->[$i][0]), cp_str($ivs->[$i][1]);
            $i++;
        }
        $line =~ s/ \z//;
        print $out "$line\n";
    }
    print $out "];\n\n";
}

emit_ranges('XID_START_RANGES', \@xid_start);
print $out "pub const XID_START_CODEPOINT_COUNT: u32 = $xid_start_count;\n\n";
emit_ranges('XID_CONTINUE_RANGES', \@xid_cont);
print $out "pub const XID_CONTINUE_CODEPOINT_COUNT: u32 = $xid_cont_count;\n\n";

print $out "/// (lo, hi, canonical combining class), ccc != 0 only, sorted/disjoint.\n";
print $out "pub const CCC_RANGES: &[(u32, u32, u8)] = &[\n";
{
    my $i = 0;
    while ($i < @ccc) {
        my $line = '    ';
        for (1 .. 6) {
            last if $i >= @ccc;
            $line .= sprintf '(%s, %s, %d), ', cp_str($ccc[$i][0]), cp_str($ccc[$i][1]), $ccc[$i][2];
            $i++;
        }
        $line =~ s/ \z//;
        print $out "$line\n";
    }
}
print $out "];\n";
print $out "pub const CCC_CODEPOINT_COUNT: u32 = $ccc_count;\n\n";

print $out "/// One-step canonical decomposition: (codepoint, first, second).\n";
print $out "/// second == 0 marks a singleton decomposition (no canonical\n";
print $out "/// decomposition in Unicode $version has a U+0000 component;\n";
print $out "/// the generator asserts this). Compatibility decompositions\n";
print $out "/// and Hangul syllables (U+AC00..=U+D7A3, algorithmic) are absent.\n";
print $out "pub const CANONICAL_DECOMPOSITIONS: &[(u32, u32, u32)] = &[\n";
{
    my $i = 0;
    while ($i < @decomp) {
        my $line = '    ';
        for (1 .. 6) {
            last if $i >= @decomp;
            $line .= sprintf '(%s, %s, %s), ', cp_str($decomp[$i][0]), cp_str($decomp[$i][1]), cp_str($decomp[$i][2]);
            $i++;
        }
        $line =~ s/ \z//;
        print $out "$line\n";
    }
}
print $out "];\n\n";

print $out "/// Primary canonical composition pairs: (first, second, composite),\n";
print $out "/// sorted by (first, second). Hangul L+V / LV+T pairs are algorithmic\n";
print $out "/// in the lexer and are not listed.\n";
print $out "pub const COMPOSITION_PAIRS: &[(u32, u32, u32)] = &[\n";
{
    my $i = 0;
    while ($i < @composition) {
        my $line = '    ';
        for (1 .. 6) {
            last if $i >= @composition;
            $line .= sprintf '(%s, %s, %s), ', cp_str($composition[$i][0]), cp_str($composition[$i][1]), cp_str($composition[$i][2]);
            $i++;
        }
        $line =~ s/ \z//;
        print $out "$line\n";
    }
}
print $out "];\n";

print STDERR "generated: XID_Start $xid_start_count cps in " . scalar(@xid_start)
    . " ranges; XID_Continue $xid_cont_count cps in " . scalar(@xid_cont)
    . " ranges; CCC-nonzero $ccc_count; canonical decompositions " . scalar(@decomp)
    . "; composition pairs " . scalar(@composition) . "\n";

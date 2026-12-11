# Nova Canonical Grammar (EBNF) — GRAMMAR v1.0.0

Single canonical surface grammar for Nova v1, derived from
`SPEC-0001.md` DLOG decisions (DLOG-0001/DLOG-0002 and the Async,
Concurrency, Visibility, Ownership, Patterns, Keywords, and Comptime
rows). Later sections MUST cite SPEC-0001 IDs and MUST NOT restate
values divergently. Where older slice specs/examples show superseded
spellings (e.g. square-bracket generics), this file wins.

## 0. Decision checklist (normative summary)

| Decision (SPEC-0001) | Canonical form in this grammar |
|---|---|
| Braces mandatory | Every block is `"{" ... "}"`; no braceless body production exists (§4) |
| Termination | `;` required after simple statements, forbidden after block statements; newline insignificant; no ASI; empty `;` invalid (SV201/SV202/SV203) (§4) |
| Errors | `Result<T,E>` with angle generics, `Ok`/`Err`, postfix `?`, `fail e;`; no try/catch/throw equivalents (§5, §7) |
| Effects | Trailing `!{...}` after the return type, before the body; closed atom set (§3.4) |
| Async (Model B) | NO `async fn`, NO `await`, NO builtin `Task[T]`/`Future`. Only `spawn { block }` inside `scope{}`, returning scope-bound `Handle<T>`; consuming call is `Handle<T>.join()`; suspension charged as the `Suspend` atom in `!{..., Suspend}` (§6, §9) |
| Concurrency | Structured `scope{}`, fair `select {}`, cleanup `shield{}`, bounded `chan` only (§6) |
| Patterns | `match { .Ctor(..) when guard => ... }`; leading-dot constructors; `when` is the only guard keyword (§5.4) |
| Visibility | Module-boundary only: optional leading `pub`; no tiered spellings (§3.1) |
| Ownership | `let` / `let mut`, `&T` / `&mut T`; NO lifetime syntax anywhere (§7) |
| Comptime | No macros v1: no macro definition or invocation production exists (§9) |

## 1. Notation

```ebnf
production   = "lhs" "::=" "rhs" ";" .
alternation  = rhs "|" rhs .
repetition   = "{" rhs "}"        (* zero or more *)
option       = "[" rhs "]"        (* zero or one *)
terminal     = '"' <literal> '"'  (* quoted literal token *)
nonterminal  = lowercase-words-joined-by-hyphens .
comment      = "(*" <text> ")"    .
```

- Quoted strings are literal terminals. `::=` separates a production
  name from its body. `|` is alternation, `{ ... }` is repetition
  (zero or more), `[ ... ]` is option (zero or one).
- "Whitespace" (space, tab, LF, CR) and comments (§2.1) may appear
  between any two tokens and are otherwise insignificant. Newlines
  have no grammatical significance anywhere (no ASI).
- A trailing comma is permitted in every comma-separated list marked
  below with an optional trailing `","`. The formatter (SPEC-0001
  Formatter row) always emits it in multiline lists and never in
  single-line lists; the grammar accepts both positions.
- `>>` at the end of nested type arguments closes two `"<"`
  generics; the lexer MUST NOT tokenise `>>` as a single operator
  inside type-argument lists (it is two closing brackets there, and
  the right-shift operator only in expression position).

## 2. Lexical structure

### 2.1 Comments

```ebnf
comment-token = "//" { <any char except LF> }
              | "/*" { <any char except the closing "*/"> } "*/" ;
```

Nested block comments are not recognised; the first `*/` closes.

### 2.2 Identifiers and keywords

```ebnf
identifier = xid-start xid-continue { xid-continue } ;
```

- An identifier is an XID identifier (Unicode 17.0.0 pin), compared
  by NFC identity, at most 255 bytes (SPEC-0001 Unicode row).
- An identifier MUST NOT be a reserved keyword (below) in a position
  expecting an identifier. Reserved keywords are recognised by exact
  spelling; all other identifier-shaped words are contextual.

Reserved keywords (hard ≤ 48, target ≤ 32), exactly:

```
pub use fn let mut const struct enum trait impl type
if else while for in match when return fail break continue
defer where as scope spawn select shield true false
```

Contextual keywords, recognised only in the positions where the
productions below use them: `comptime`, `move`, `inout`, `self`,
`Self`, `async`, `await`, `effects`. The last three are reserved
solely so the front end can diagnose migration errors E2001–E2003;
they have NO production in this grammar (§9).

Banned constructs with legal identifier spellings (SPEC-0001
Keywords row; their *forms* are diagnosed, the words are not
keywords): `try`, `catch`, `throw`, `class`, `new`.

### 2.3 Literals

```ebnf
integer-literal = decimal-literal
                | "0x" hex-digit  { ["_"] hex-digit }
                | "0o" octal-digit { ["_"] octal-digit }
                | "0b" binary-digit { ["_"] binary-digit } ;
decimal-literal = digit { ["_"] digit } ;
float-literal   = digit { ["_"] digit } "."
                  digit { ["_"] digit }
                  [ ("e" | "E") ["+" | "-"] digit { ["_"] digit } ] ;
char-literal    = "'" <single Unicode scalar, or escape> "'" ;
string-literal  = '"' { string-part } '"' ;
byte-string     = "b" '"' { <byte or escape, no interpolation> } '"' ;

string-part     = <any char except '"' , '\' , and interpolation-open>
                | escape
                | "{{" | "}}"
                | "{" expression "}" ;
escape          = "\" ( '"' | "\" | "n" | "r" | "t" | "0"
                       | "x" hex-digit hex-digit
                       | "u" "{" hex-digit { hex-digit } "}" ) ;
```

- Bases are lowercase `0x`/`0o`/`0b` only. `_` appears only between
  digits. There are NO literal suffixes (use ascription
  `let x: u8 = 255;` or the conversion call `u8(255)`, SPEC-0001
  Numerics row). A literal outside its target type's range is a
  compile error; an unconstrained integer literal defaults to `i64`,
  an unconstrained float literal to `f64`.
- Primitive type names (ordinary identifiers with builtin meaning,
  not keywords): `i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 f16 f32
  f64` (`f16` is storage-only; arithmetic promotes to `f32`), plus
  `char`, `str`, `Bool`, `Unit`. There is no `isize`/`usize`.
- String interpolation: `{expr}` inside a string literal embeds an
  expression; `{{` and `}}` are literal braces. Byte strings
  (`b"..."`) never interpolate.
- Identifiers in string interpolation positions are expressions,
  not text. Grapheme segmentation is stdlib-only, never syntax.

### 2.4 Operators and punctuation (tokens)

```
->  =>  ::  ..  ..=  ==  !=  <=  >=  &&  ||  <<  >>
+=  -=  *=  /=  %=   |  &  ^  (single-char punctuation)
<   >   =   +   -   *   /   %   !   ?   .   ,   ;   :   @   ( )
[   ]   {   }
```

`!` is the logical-NOT prefix operator in expression position and
the effect-set introducer in signature position (§3.4); the two
never collide because an effect set appears only after a signature's
return type (or after `-> Type` in a function type). `!=` is a
single token in expression position. There is no macro invocation
token `ident!{...}` or `ident!(...)` (§9).

## 3. Declarations

```ebnf
source-file = { top-item } ;

top-item    = use-decl
            | [ visibility ] item ;

visibility  = "pub" ;

use-decl    = [ visibility ] "use" path [ "as" identifier ] ";" ;

item        = fn-decl
            | struct-decl
            | enum-decl
            | trait-decl
            | impl-decl
            | type-decl
            | const-decl
            | module-decl ;

module-decl = [ visibility ] "mod" identifier block ;
```

Visibility is module-boundary only (SPEC-0001 Visibility row):
`pub` means exported from the containing module; absence means
unexported and reachable only within the defining module subtree.
A `pub use` facade is capped by module reach. There is NO
`pub(crate)`, NO `pub(super)`, and no other visibility production.

Simple top-level items (`use`, alias, and `const` declarations) end
with `;`. Block top-level items (`fn`, `struct`, `enum`, `trait`,
`impl`, `mod`) end at their closing `}` and MUST NOT be followed
by `;` (§4).

### 3.1 Functions

```ebnf
fn-decl     = [ visibility ] [ "comptime" ] fn-head block ;
fn-head     = "fn" fn-name [ generic-params ]
              "(" [ parameter-list ] ")"
              [ "->" type ]
              [ effect-set ]
              [ where-clause ] ;
fn-name     = identifier ;
parameter-list = parameter { "," parameter } [ "," ] ;
parameter   = receiver-param
            | [ "mut" ] pattern ":" type [ "const" ] ;
receiver-param = [ "&" [ "mut" ] ] "self" ;
generic-params = "<" generic-param { "," generic-param } [ "," ] ">" ;
generic-param  = identifier [ ":" bound-list ] ;
```

- The body block is mandatory: there is no body-less `fn` outside a
  trait declaration (§3.5). Braces are mandatory (DLOG-0001).
- `"const"` after a parameter type marks a comptime-constant
  parameter (e.g. bounded-channel capacities); the value is checked
  semantically, never defaulted.
- If the return type is omitted the function returns `Unit`.
- Effects are trailing: the effect set, when present, appears after
  the return type (or after the parameter list if no return type is
  written) and before the body block. `!{}` is the empty (pure) set
  and MAY be written explicitly.

### 3.2 Effect sets (closed atom set)

```ebnf
effect-set  = "!" "{" [ effect-atom { "," effect-atom } [ "," ] ] "}" ;
effect-atom = "alloc" | "panic" | "sync" | "log" | "Suspend"
            | "ClockRead"
            | "EnvRead" | "EnvWrite"
            | "FsCreate" | "FsDelete" | "FsMetadata"
            | "FsRead" | "FsWrite"
            | "IoRead" | "IoWrite"
            | "NetConnect" | "NetListen" | "NetRecv" | "NetSend"
            | "ProcessControl" | "ProcessSpawn"
            | "RandomRead" | "ThreadSpawn" ;
```

The atom set is closed (SPEC-0001 Effects row, DLOG-0002 as resolved
by the Async row): the 18 granular atoms `ClockRead EnvRead
EnvWrite FsCreate FsDelete FsMetadata FsRead FsWrite IoRead
IoWrite NetConnect NetListen NetRecv NetSend ProcessControl
ProcessSpawn RandomRead ThreadSpawn`, plus the retained atoms
`alloc`, `panic`, `sync`, `log`, and `Suspend`. No other atom
spelling is legal; in particular there is no coarse `io`/`fs`/`net`
atom, no `spawn` atom (the `spawn { block }` construct charges
`ThreadSpawn`), and no atom for the rejected async model (§9) —
suspension is charged as `Suspend`. Effect subtyping is by subset:
inferred effects MUST be a subset of the declared set
(over-declaration is permitted, with an unused-effect warning).

### 3.3 Types

```ebnf
type        = projection-type
            | "fn" "(" [ type { "," type } [ "," ] ] ")"
              [ "->" type ] [ effect-set ]
            | "&" [ "mut" ] type
            | "(" ")"                                  (* Unit *)
            | "(" type "," type { "," type } [ "," ] ")" (* tuple *)
            | path-type ;

path-type   = identifier [ "::" identifier { "::" identifier } ]
              [ "<" type-arg-list ">" ] ;
type-arg-list = type-arg { "," type-arg } [ "," ] ;
type-arg    = type | const-expr ;
const-expr  = integer-literal | identifier | "-" integer-literal ;

projection-type = "<" type "as" trait-ref ">" "::" identifier ;
trait-ref   = path-type | fn-trait-ref ;
fn-trait-ref = "Fn" "(" [ type { "," type } [ "," ] ] ")"
               [ "->" type ] [ effect-set ] ;
bound-list  = bound { "+" bound } ;
bound       = trait-ref ;

where-clause = "where" where-bound { "," where-bound } [ "," ] ;
where-bound  = type ":" bound-list ;
```

- Generics use ANGLE brackets everywhere: `Result<T,E>`,
  `Handle<T>`, `Chan<T>`. Square-bracket spellings are NOT type
  syntax. `[ ... ]` in expression position is indexing, slicing,
  or a list literal only (§5).
- Documented exception (`spec/indexed.md`): the indexed builtins
  `Array[T, N]`, `Tensor[T, S]`, `Bytes[N]` — and the indexed-spec
  call spellings `reshape[Target]` / `reshape_checked[Target]` —
  retain square brackets and MUST NOT be angle-converted. This
  exception is confined to those indexed names; every other generic
  (`Result<..>`, `Vec<..>`, `Option<..>`, `Handle<..>`, ...) is angle.
- `Result<T,E>` is the canonical error type: `Ok`/`Err` values,
  postfix `?` propagation (direct `From<E1> for E2` only, no
  transitive closure), and must-use checking are semantic rules
  (NOVA-E001..E007), not grammar productions.
- Associated types are the sole mechanism for impl-determined
  outputs (SPEC-0001 Associated types row): the projection form
  `<T as Trait<Args>>::Assoc` is the general spelling; `T::Assoc`
  via `path-type` is legal only when unambiguous. Trait generic
  parameters are independent inputs only. There are no default
  associated types and no GATs (§3.5).
- Reference types are `&T` and `&mut T` only. There is NO lifetime
  production anywhere in this grammar: no `'a`-style parameter,
  argument, or bound exists in type position (region inference is
  user-invisible, SPEC-0001 Ownership row). A `'` token in type
  position is a syntax error, not a lifetime.
- `const-expr` type arguments cover comptime-constant indices and
  binders (kind checking is governed by the indexed-types spec,
  not by this surface grammar).

### 3.4 Composite types and constants

```ebnf
struct-decl = [ visibility ] "struct" identifier [ generic-params ]
              [ where-clause ] "{" field-decls "}" ;
field-decls = [ field-decl { "," field-decl } [ "," ] ] ;
field-decl  = identifier ":" type ;

enum-decl   = [ visibility ] "enum" identifier [ generic-params ]
              [ where-clause ] "{" variants "}" ;
variants    = variant { "," variant } [ "," ] ;
variant     = "." identifier
              [ "(" type { "," type } [ "," ] ")" | struct-body-types ] ;
struct-body-types = "{" field-decls "}" ;

type-decl   = [ visibility ] "type" identifier [ generic-params ]
              [ where-clause ] "=" type ";" ;

const-decl  = [ visibility ] "const" identifier ":" type
              "=" expression ";" ;
```

Enum variants are written with a leading dot, in the declaration
and at every use site (`.Inc(n)`, `.Get`); bare constructor names
in pattern or expression position are syntax errors (§5.4).

### 3.5 Traits and implementations

```ebnf
trait-decl  = [ visibility ] "trait" identifier [ generic-params ]
              [ ":" bound-list ] [ where-clause ]
              "{" trait-items "}" ;
trait-items = { trait-item } ;
trait-item  = fn-head ";"                      (* no default body *)
            | "type" identifier [ generic-params ] ";"   (* no default *)
            | const-decl ;

impl-decl   = "impl" [ generic-params ]
              [ trait-ref "for" ] type
              [ where-clause ] "{" impl-items "}" ;
impl-items  = { impl-item } ;
impl-item   = [ visibility ] [ "comptime" ] fn-head block
            | "type" identifier [ generic-params ] "=" type ";" ;
```

Coherence and the orphan rule (trait local OR `Self` head local)
are semantic (SPEC-0001 Associated types row). Associated-type
declarations in a trait have NO `= Type` default production, and
implementation bindings in an `impl` have NO bound-list production;
specialisation does not exist in v1.

### 3.6 Paths

```ebnf
path        = [ "." ] identifier { "::" identifier }
              [ "<" type-arg-list ">" ] ;
```

A leading `.` in path position denotes an inferred constructor
path (`.Ctor`), resolved against the expected type. `::` joins
module and item segments; a trailing segment may carry its own
angle type arguments as in `path-type` (§3.3).

## 4. Statements, blocks, and termination

```ebnf
block           = "{" { statement } [ tail-expression ] "}" ;
tail-expression = expression ;

statement       = block-statement
                | simple-statement ";" ;
simple-statement = let-stmt
                 | assign-stmt
                 | expr-stmt
                 | "return" [ expression ]
                 | "fail" expression
                 | "break"
                 | "continue"
                 | "defer" expression ;
block-statement  = if-expr
                 | while-stmt
                 | for-stmt
                 | match-expr
                 | scope-expr
                 | shield-expr
                 | select-expr
                 | spawn-expr
                 | defer-block
                 | block ;
defer-block      = "defer" block ;

let-stmt         = "let" [ "mut" ] pattern
                   [ ":" type ] "=" expression ;
assign-stmt      = place assign-op expression ;
assign-op        = "=" | "+=" | "-=" | "*=" | "/=" | "%=" ;
place            = expression ;   (* place-ness is semantic, §8 *)
expr-stmt        = expression ;   (* excluding block-headed forms *)
```

Normative termination rules (SPEC-0001, SV201/SV202/SV203):

1. `;` is REQUIRED after every simple statement (`let`,
   assignment, expression statement, `return`, `fail`, `break`,
   `continue`, `defer expr`) and FORBIDDEN after every block
   statement (`if`/`else`, `while`, `for`, `match`, `scope`,
   `shield`, `select`, `spawn`, `defer { block }`, bare block).
2. A block's final `tail-expression` (the value of a block used as
   an expression) takes NO `;`. A simple statement nested inside a
   block still takes its `;` even if its expression contains
   blocks, e.g. `let h = spawn { ... };`.
3. There is NO empty statement: a lone `;` is a syntax error
   (SV201/SV202/SV203). Newlines are insignificant; there is no
   automatic semicolon insertion. Two simple statements on one line
   need their `;` separators; one simple statement split across
   lines needs exactly one `;`, at its end.
4. Braces are mandatory on every block: `if`, `else`, `while`,
   `for`, `fn`, `match`, `scope`, `spawn`, `select`, `shield`,
   `defer { ... }`, trait/impl/struct/enum bodies. There is no
   braceless or single-statement-body production anywhere.

Control-flow statements:

```ebnf
if-expr    = "if" expression block
             [ "else" ( block | if-expr ) ] ;
while-stmt = "while" expression block ;
for-stmt   = "for" pattern "in" expression block ;
```

The condition/scrutinee expression in `if`, `while`, `for`, and
`match` MUST NOT be a brace-headed form (struct literal or block)
at its outermost level; the following `block` is unambiguous.

## 5. Expressions

Precedence, loosest to tightest (binary operators left-associative
unless noted):

| Level | Forms |
|---|---|
| assignment (statement only, right-assoc) | `= += -= *= /= %=` |
| range | `..` `..=` (non-associative) |
| logic or / and | `||` , `&&` |
| comparison | `== != < <= > >=` (non-associative) |
| bitwise | `|` , `^` , `&` |
| shift | `<<` `>>` |
| additive | `+` `-` |
| multiplicative | `*` `/` `%` |
| unary | `-` `!` `&` `[mut]` (prefix) |
| postfix | call, trailing closure, index/slice, field/method, `?` |

```ebnf
expression = range-expr ;
range-expr = logic-or [ (".." | "..=") [ logic-or ] ] ;
logic-or   = logic-and { "||" logic-and } ;
logic-and  = equality { "&&" equality } ;
equality   = bitwise-or [ ("==" | "!=" | "<" | "<=" | ">" | ">=")
                          bitwise-or ] ;
bitwise-or = bitwise-xor { "|" bitwise-xor } ;
bitwise-xor = bitwise-and { "^" bitwise-and } ;
bitwise-and = shift-expr { "&" shift-expr } ;
shift-expr = additive { ("<<" | ">>") additive } ;
additive   = multiplicative { ("+" | "-") multiplicative } ;
multiplicative = unary-expr { ("*" | "/" | "%") unary-expr } ;
unary-expr = ("-" | "!" | "&" [ "mut" ]) unary-expr
           | postfix-expr ;
postfix-expr = primary-expr { postfix-op } ;
postfix-op   = call-args [ trailing-closure ]
             | index-args
             | "." identifier [ "<" type-arg-list ">" ] [ call-args ]
             | "?" ;
call-args    = "(" [ argument { "," argument } [ "," ] ] ")" ;
argument     = [ identifier ":" ] expression ;
index-args   = "[" expression "]"
             | "[" [ expression ] (".." | "..=") [ expression ] "]" ;
```

- Postfix `?` (try operator) propagates `Err` from a
  `Result<T,E>` expression into the enclosing function's error
  type via a direct `From<E1> for E2` only (SPEC-0001 Errors row).
- Labelled arguments (`on: xs`, `budget: 4`, `capacity: 8`) are
  the `identifier ":"` form of `argument`; labels are part of the
  callee's signature, not positional sugar.
- A trailing closure may follow a call's closing `)` directly:
  `par_map(on: xs, budget: 2) { |x| Ok(x) }`. The closure block is
  `{ "|" params "|" body "}"` with braces and `|` delimiters
  mandatory; it is not a statement block and takes no `;` of its
  own (an enclosing simple statement supplies its `;`).
- Integer overflow, division by zero, and bad shifts trap at
  runtime (exit 101); they never wrap (SPEC-0001 Numerics row).

```ebnf
primary-expr = literal
             | path
             | "(" ")"                                  (* Unit *)
             | "(" expression "," expression
                 { "," expression } [ "," ] ")"        (* tuple *)
             | "(" expression ")"                      (* grouping *)
             | list-literal
             | struct-literal
             | closure-expr
             | if-expr | match-expr
             | scope-expr | shield-expr | select-expr | spawn-expr

literal      = integer-literal | float-literal
             | char-literal | string-literal | byte-string
             | "true" | "false" ;
list-literal = "[" [ expression { "," expression } [ "," ] ] "]" ;
struct-literal = path "{" field-inits "}" ;
field-inits  = field-init { "," field-init } [ "," ] ;
field-init   = identifier [ ":" expression ] ;
closure-expr = "|" [ closure-params ] "|"
               ( expression | block ) ;
closure-params = closure-param { "," closure-param } [ "," ] ;
closure-param  = [ "mut" ] pattern [ ":" type ] ;
```

`Ok(...)` and `Err(...)` are ordinary constructor calls on the
builtin `Result<T,E>` constructors; `.Ctor(...)` paths (§3.6) are
the inferred-constructor spelling for enum values. Struct
literals MUST NOT appear unparenthesised as an `if`/`while`/`for`/
`match` condition (§4 note).

### 5.1 `match` expressions and patterns

```ebnf
match-expr = "match" expression "{" match-arms "}" ;
match-arms = { match-arm } ;
match-arm  = [ pattern-alternatives ]
             [ "when" expression ]
             "=>" arm-result "," ;
pattern-alternatives = pattern { "|" pattern } ;
arm-result = "fail" expression | expression | block ;

pattern    = [ pattern-mode ] pattern-core [ "@" pattern ] ;
pattern-mode = "&" | "inout" | "move" ;
pattern-core = "."
               identifier [ "(" pattern-list ")" | struct-pattern ]
             | identifier
             | "_"
             | literal-pattern
             | "(" [ pattern-list ] ")"
             | path "{" struct-pattern-fields "}" ;
pattern-list = pattern { "," pattern } [ "," ] ;
struct-pattern-fields =
               [ struct-pattern-field
                 { "," struct-pattern-field } [ "," ] ]
               [ ".." ] ;
struct-pattern-field = [ identifier ":" ] pattern ;
literal-pattern = integer-literal | char-literal
                | string-literal | "true" | "false" ;
```

- Constructor patterns REQUIRE the leading dot: `.Ctor(..)`,
  `.Ok(s)`, `.Err(_)`. A bare constructor identifier in pattern
  position binds a new variable instead; there is no other
  reading. Float literals are NOT patterns (no float pattern
  production exists).
- `when guard` is the only guard form; the `if`-guard spelling is
  illegal. Alternatives are `|`-joined; `@` binds the whole match
  (`name @ pattern`). Pattern modes `&` / `inout` / `move` prefix a
  pattern (pointer/mutable/move matching, SPEC-0001 Patterns row).
- Every arm result is terminated by the arm's `,` (including
  `fail e` arms, whose `,` stands in place of the statement `;`).
  Exhaustiveness is checked semantically with a witness error
  (missing variants are diagnosed, never defaulted).
- `match` without a scrutinee is not a separate form: matching on
  `Bool` values `true`/`false` covers guard-only matching.

## 6. Concurrency constructs (Model B)

```ebnf
scope-expr  = "scope" block ;
spawn-expr  = "spawn" block ;
shield-expr = "shield" block ;
select-expr = "select" "{" select-arms "}" ;
select-arms = select-arm { select-arm } ;
select-arm  = ( "_" | expression ) "=>" arm-result "," ;
```

Normative semantics (SPEC-0001 Async + Concurrency rows):

- `scope { ... }` is the only task-owning context. `spawn { block }`
  (braces mandatory, no call parentheses, no `task{}` synonym)
  creates a task ONLY inside a `scope {}` and returns a
  scope-bound `Handle<T>` whose `T` is the block's tail type.
  There are no detached tasks: scope exit auto-joins every unjoined
  handle, the first undelivered error in spawn order wins, and
  siblings are cancelled and cleaned up before the scope returns.
  A `Handle<T>` MUST NOT escape its scope.
- `handle.join()` — postfix method call on `Handle<T>` (§5) — is
  the consuming join: it returns the task's `T` (child errors are
  delivered as `Err`, cancellation as `Cancelled`, cyclic waits as
  `DeadlockError`, per the concurrency spec) and is charged the
  `Suspend` effect. Joining is a cooperative checkpoint, as are
  `chan` send/recv, `sleep`, `select`, and scope exit; these are
  the ONLY cancellation checkpoints.
- `select { ... }` waits on channel send/recv expressions (arms
  guard on the operation expression) with an optional `_` default
  arm. Selection is fair via a per-task/site rotated cursor
  advanced on ties only; there is no priority production.
- `shield { block }` suppresses cooperative cancellation delivery
  inside the block (cleanup code); delivery resumes at the first
  checkpoint after the shield exits. `shield` never suppresses
  traps.
- `chan` is a builtin constructor, not a keyword:
  `chan<T>(capacity: N)` with angle generics and a REQUIRED
  comptime-constant capacity `N > 0`. There is no unbounded or
  default-capacity production. Channels are bounded
  `Chan<T>` values exchanged between tasks of one scope.
- Scheduling is a deterministic single-worker cooperative
  scheduler in v1; `spawn` charges `ThreadSpawn`, and `join` /
  `recv` / `send` / `select` charge `sync` in addition to
  `Suspend` where they suspend.

## 7. Ownership-visible syntax

```ebnf
(* let / let mut and &T / &mut T are the whole ownership surface *)
```

- `let x: T = e;` is immutable; `let mut x: T = e;` is a mutable
  place. Parameters follow the same rule (`[ "mut" ] pattern`,
  §3.1; `&mut self` receivers via `receiver-param`).
- `&T` / `&mut T` are the only reference types. There is NO
  lifetime syntax in any production: region inference binds
  borrows invisibly, and move/drop/`defer` cleanup is a unified
  LIFO stack per scope (§4 `defer` statements, SPEC-0001 Ownership
  row). `finally` does not exist.
- Non-`Copy` values move on assignment, argument pass, and return;
  `Copy` determination is semantic. (FFI/raw pointers do not
  exist in v1, so no escape hatch production is offered.)

## 8. Semantic constraints stated at syntax level

These are checker obligations that the grammar deliberately leaves
to later conformance levels; violating code is ill-formed even
though it parses:

1. `spawn { block }` outside a `scope {}` (E2004-class scope
   error); `Handle<T>` escaping its scope; `join()` called twice
   or after scope exit.
2. `chan<T>(capacity: ...)` with a missing, non-constant, or zero
   capacity; unbounded channel spellings.
3. Result must-use: an unused `Result<T,E>` value (statement
   expression without `?`, binding discard, or tail position in a
   `Unit` block) is an error (NOVA-E001..E007). `fail e;` outside
   a `Result`-returning context is an error.
4. Non-exhaustive or redundant `match` arms; float patterns;
   guards on constant patterns that are not `Bool`-typed.
5. Unused-effect warnings are permitted (inferred ⊆ declared);
   inferred ⊄ declared is an error.
6. Comptime evaluation limits (fuel 1,000,000, depth 256,
   ≤64 MiB) and `reflect<T>` being comptime-only are semantic
   (SPEC-0001 Comptime row); the grammar exposes no comptime-only
   production beyond the optional `comptime` qualifier on `fn`.

## 9. Non-goals: forms this grammar does not contain

The following have NO production above and MUST be rejected by the
front end (the first three with migration diagnostics E2001–E2003):

| Rejected form | Status |
|---|---|
| `async fn` / `async` blocks | reserved word; suspension is `Suspend` + `spawn`/`join()` |
| prefix or postfix `await` | reserved word; `handle.join()` replaces it |
| builtin `Task[T]` / `Future` types | reserved identifier; `Handle<T>` replaces it |
| `task{}` blocks, detached spawn | no production; `spawn` only inside `scope{}` |
| square-bracket generics `Result[T,E]` | `[` is index/slice/list only |
| braceless bodies, newline termination, empty `;` | SV201/SV202/SV203 parse errors |
| `pub(crate)` / `pub(super)` and any tiered visibility | module-boundary `pub` only |
| lifetime parameters/arguments (`'a` in type position) | region inference; no production |
| macros of any spelling (definition or invocation) | none in v1; `!` introduces effects only |
| `try`/`catch`/`throw`/`raise` constructs, `effects {}`/`effects []`/`requires` effect spellings, algebraic handlers (`handle`/`perform`) | no production; `Result<T,E>` + `fail e;` + trailing `!{...}` only |
| `if let` | use `match { .Ctor(..) when guard => ... }` |
| effect atoms `io`/`fs`/`net`/`clock`/`env`/`async`/`spawn` (atom position) | closed atom set, §3.2 |
| numeric suffixes, `isize`/`usize`, `finally` | no production; see §2.3, §7 |

## 10. Worked example (canonical spellings)

```nova
pub fn fetch_pair(ch: Chan<i64>) -> Result<i64, str> !{ThreadSpawn, Suspend, sync} {
    scope {
        let handle: Handle<i64> = spawn {
            shield {
                recv(ch)
            }
        };
        let total = select {
            recv(ch) => Ok(handle.join()),
            _ => Err("timeout"),
        }?;
        Ok(total)
    }
}
```

Reading note: this fragment is grammar-canonical (braces, `;`,
angle generics, trailing `!{...}`, `spawn { block }`,
`Handle<T>.join()`, `scope`/`select`/`shield` blocks) and
schematic in its channel/std-lib details. A `match` arm in
canonical form:

```nova
match msg {
    .Inc(n) when n > 0 => Ok(state + n),
    .Inc(_) | .Get => Ok(state),
}
```

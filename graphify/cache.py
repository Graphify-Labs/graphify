# per-file extraction cache - skip unchanged files on re-run
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import warnings
from collections.abc import Callable, Iterable
from pathlib import Path

# Output directory name — override with GRAPHIFY_OUT env var for worktrees or
# shared-output setups. Accepts a relative name ("graphify-out-feature") or an
# absolute path ("/shared/graphify-out"). Single source of truth in graphify.paths
# (#1423); re-exported here as _GRAPHIFY_OUT for the existing call sites.
from graphify.paths import GRAPHIFY_OUT as _GRAPHIFY_OUT
from graphify.paths import os_long_path as _os_long_path
from graphify.paths import resolve_cached as _resolve_cached
from graphify.paths import stash_preread_bytes as _stash_preread_bytes
from graphify.paths import os_replace_with_fallback as _os_replace_with_fallback

# AST cache entries are the output of graphify's own extractor code, so they
# are only valid for the version that wrote them: keying purely on file
# content means extractor fixes shipped in a new release keep serving stale
# pre-fix results. The AST cache is therefore namespaced by package version,
# cache-key schema and tree-sitter grammar versions
# (cache/ast/v{version}-s{schema}-g{grammars}/), with entries from other
# versions, schemas, or grammar sets removed on first use. The semantic cache
# is deliberately NOT versioned — its entries are
# produced by the LLM from file contents, and invalidating them on every
# release would re-bill extraction for unchanged files.
try:
    from importlib.metadata import version as _pkg_version

    _EXTRACTOR_VERSION = _pkg_version("graphifyy")
except Exception:
    _EXTRACTOR_VERSION = "unknown"

# Bump when AST cache-key semantics change independently of the package version.
_AST_CACHE_SCHEMA = 75  # Lua: a function written as an assignment (`local f = function() end`, `M.f = function() end`, a table-constructor field) is extracted as a function node, and Lua imports are read from require calls rather than the text of a local declaration (#6335); Swift: a call on a freshly constructed instance (`Service().fetch()`) binds to the constructed type's method, failing closed on an unknown type, a method result or an ambiguous same-named type (#6436); Java: a method's local-variable declarations, including for-each, try-with-resources and catch locals and their generic arguments, emit `references` edges to their types, skipping `var` and in-scope type parameters (#6430); so cached Lua, Swift and Java extractions re-run; prior (74): Python: an import edge records whether a later module-level class, def or assignment rebinds its name, so `import m as M` then `class M:` resolves `M.f()` to the class, and an `if`/`else` split between the two emits no edge (#6427); and a nested type and a same-cased method declared in one scope get distinct node ids instead of the method node being dropped when the type is declared first (#6362), across the tree-sitter method languages; so cached Python extractions, and extractions where a nested type collides with a same-cased method, re-run; prior (73): C#: a same-file `new Type()` or `new Ns.Type()` binds to the type in the caller's namespace instead of the last same-named type in the file (#6373); PHP: a bare `foo()` call no longer binds to a same-named class method, only a free function (#6374); Swift: a bare `foo()` call no longer binds to an unrelated same-file class method (#6375); Ruby: a call on `Klass.new(...)` binds to the class's instance method and construction edge, and an instance receiver no longer binds to a `def self.m` singleton (#6381); Kotlin: a chained factory/call-result receiver binds to its return type's owner and fails closed when the return type is unknown or overloaded (#6357); Java/C#/Scala/C++: a bare `foo()` call no longer binds to an unrelated same-file class method once the caller's own class, in-file bases and enclosing classes are exhausted, including inline methods in C++ headers (#6358); Python: a capitalized module alias or package (`import m as M; M.f()`, `import Config`) resolves case-sensitively, every alias of a module is kept, and a function value returned or assigned through a renamed import alias is traced as an indirect call (#6400, #6413); so cached C#, PHP, Swift, Ruby, Kotlin, Java, Scala, C++ and Python extractions re-run; prior (72): Scala: a method call binds by the receiver's declared type instead of self or name alone (#6338); Ruby: a method call binds by the receiver's class and `self.class.m()` resolves to a singleton method, an untyped or ambiguous receiver emitting no edge (#6319); Zig: a dotted method call binds to its receiver's type instead of the first same-named method, an external or unknown receiver fabricating no local edge (#6316); Dart: statements in a top-level function body are no longer scanned as declarations (#6320); OCaml: definition ids are qualified by their enclosing module so same-named members of sibling modules stay distinct (#6317); PowerShell: a `function script:Foo` declaration is named `Foo` so a bare call resolves (#6128); Rust: a method call on a chained field receiver resolves through its return type and fails closed when untyped (#6311); and a bare JS/TS call or identifier reference no longer binds to a same-file class method (#6298); so cached Scala, Ruby, Zig, Dart, OCaml, PowerShell, Rust and Astro extractions re-run; prior (71): Python: a `from pkg import mod` submodule binds so `mod.f()` resolves (#6197), a parameter/local named like an imported module is not that module (#6169), and an external/unresolved import in an annotation no longer fabricates a reference edge (#6176); Kotlin: `super.method()` binds up the base chain (#6238), a same-file `object X` call resolves through its owner (#6234), a chained call no longer binds to an unrelated anonymous object (#6235), and a function parameter that shadows a member suppresses the member binding (#6237); Rust: a method call on a struct-literal (#6243) or chained-factory (#6245) receiver resolves through its type; a C# call in a field/property initializer is credited to the class (#6262); Pascal regex-fallback extraction handles bodyless classes, `class of` refs and implementation-section types (#6257); a Java qualified `new pkg.Outer.Inner()` resolves through the declaring type (#6254); and an Objective-C dot-read links to a sibling getter only with a verified receiver (#6252) while a getter read and an explicit message send stay distinct edges (#6253); so cached Python, Kotlin, Rust, C#, Pascal, Java and Objective-C extractions re-run; prior (70): A Go member call on a factory-typed or chained receiver (`x := pkg.NewFoo(); x.M()`, `pkg.NewBase().Ping()`) resolves through the factory's single return type (#6058); a PHP `self::`/`static::`/`parent::`/`$this` call inside a closure resolves to the enclosing method's class (#6084), and a nullsafe `$obj?->method()` resolves while a typed receiver binds by scope so it no longer over-binds to an unrelated same-named method or emits a false self-loop (#6125); and a Python name bound by `with`/`except`/`match`/a function-local import no longer fabricates a false indirect call to a same-named module function (#6166), while `pkg.mod.f()` after a plain `import pkg.mod` resolves to the submodule function (#6168); so cached Go, PHP and Python extractions re-run; prior (69): A Go method call on a composite literal (`Greeter{}.Greet()`, `(&Greeter{}).M()`, cross-package) resolves through the literal's type (#6194), and a method value stored in a composite literal, map, struct or select receive is traced as an indirect call (#6121); each Kotlin overload in a class gets its own signature-keyed node so delegating overloads and self-recursion no longer collapse (#6118), a Kotlin file using an explicit backing field (`field =`) is recovered instead of collapsing into an error region (#6181), a Kotlin local function's calls are attributed to its enclosing function (#6186), and a Kotlin typealias emits a reference edge to its target type (#6221); and a Markdown `#` heading inside an HTML comment is no longer emitted as a heading node (#6167) while an author-declared `name:: [[Target]]` wikilink predicate is stamped on the page's reference edge (#6072); so cached Go, Kotlin and Markdown extractions re-run; prior (68): An Objective-C message resolves by receiver owner and selector (arity/case-exact), so a selector shared with a sibling class no longer emits a duplicate or wrong-class edge (#6104); an enum-only Objective-C header (NS_ENUM, no @interface) is extracted instead of failing as C (#6114); and an Objective-C enumerator carrying an `__attribute__` keeps the whole enum body (#6116); a Kotlin call receiver under a `!` prefix keeps its edge (#6112), a bare `class X : Base` supertype is emitted as inherits (#6110), and a call through a foreign-typed factory result no longer fabricates a self-recursion edge (#6106); a Java call binds through a package-qualified static (`app.Util.add()`) (#6099), an interface/class supertype resolves to its real definition rather than an anonymous same-named class (#6108), and calls in Java field initializers and `{}`/`static {}` blocks are credited to the class (#6132); and a C++ cross-file `ns::func()` call binds to the unique namespace-qualified free function (#6098) while calls in a constructor's initializer list are credited to the constructor (#6131); so cached Objective-C, Kotlin, Java and C++ extractions re-run; prior (67): A Java/C# call falls back to the first-declared overload among those whose arity can take the call, so a call never binds an overload its arity rules out (#5968); a Python function that calls the same callee more than once keeps every call site instead of collapsing them to one (#5969); a Go method call through an embedded type resolves to the promoted method, with a struct's field names stamped so a field hides a same-named promoted method (#6031); a function-like block macro misparsed inside a C/C++ body has its inner calls walked with the enclosing function instead of dropped (#6006); a SQL routine created right after a `DO $$...$$` block takes its line from its own name rather than the merged node's start (#6046); and an embedded image in a Markdown file is recorded as a citable file reference (#5887); so cached Java, C#, Python, Go, C/C++, SQL and Markdown extractions re-run; prior (66): A Python `@overload`-ed nested function is located at its implementation (the def with a body) instead of the first `@overload` stub (#5955); a Python method call on a fresh instance (`Cls().m()`) resolves to Cls's method, left unresolved when the module rebinds `Cls`, a local import replaces it, or a local shadows it (#5927); a Java method reference (`Type::method`, including a qualified `pkg.Type::method`) links to the method it names (#5924); a Java parameter hides a same-named field whatever its type (#5925); and a Kotlin function reference (`::name`, including inherited and imported functions) links to the function it names, fail-closed on overload or cross-class ambiguity (#5926); so cached Python, Java and Kotlin extractions re-run; prior (65): A Go file under the module-root `vendor/` resolves its package by the import path (`<path>`, not `vendor/<path>`), so member calls into vendored code bind to the real definition (#5837); and a Go file whose declaration is a blank identifier (`func _()`, as in generated `_string.go`) keeps its own file node instead of being replaced by the blank-func node (#5858); so cached Go extractions re-run; prior (64): A Python `@overload`-ed function or method is located at its implementation (the def with a body) instead of the first `@overload` stub, so its node and a call to it carry the implementation's source line (#5891); so cached Python extractions re-run; prior (63): A C++ project-qualified type reference (`ns::Clock::duration`) binds only to a matching definition instead of over-binding onto an unrelated same-named symbol (#5219); a bash `source` resolves through a variable a loaded file itself sets, last-load-wins and fail-closed on unknown bases (#5574); a JavaScript `require()` outside a declarator (nested in an expression, an array, or returned) emits an import edge attributed to its enclosing callable (#5731); and a Python call no longer fabricates an `indirect_call` to an unrelated same-named nested function when an enclosing-function variable shadows the name (#5658); so cached C++, bash, JavaScript and Python extractions re-run; prior (62): A Dart generic type parameter (`class Box<T extends Base>`) and a Rust one (`struct Box<T: Trait>`, including associated items under an `impl`/`trait`, lifetimes and const generics left alone) are no longer emitted as spurious type references, scoped to the generic declaration so a real same-named type still resolves (#5683, #5680); a Java interface method call additively dispatches to its implementers, arity-matched and constructor-excluded (#5323); a VB.NET call resolves cross-file to a Module member, a typed local's member, or a C# static, fail-closed on ambiguity (#4573); and a TypeScript call binds through an optional typed property (`deps.port?.inspect()`), requiring a guard or assertion for each optional hop (#5655); so cached Dart, Rust, Java, VB.NET and TypeScript extractions re-run; prior (61): A TypeScript generic type parameter (`class Box<T extends Base>`, the `T` uses) is no longer emitted as a spurious type reference, scoped to the generic declaration so a real same-named type still resolves (#5689); a Python PEP 695 generic type parameter (`class Box[T]`, `def f[T]`, `type Alias[T]`) is likewise skipped when collecting type references (#5682); so cached TypeScript and Python extractions re-run; prior (60): A Swift identifier named like a declaration modifier (`prefix`, `open`, `public`, ...) after `return` in a switch case body is grouped so tree-sitter-swift no longer reads it as a modifier, and the file extracts fully; the wrap is limited to switch cases, so a modifier-like identifier under a non-switch parse error is left alone (#5006); so cached Swift extractions re-run; an Apex method's return type is recognized when it carries a dot (`Database.QueryLocator`) or a comma inside a generic argument (`Map<String, Object>`, `List<Map<String, Id>>`): the old bare `[\w<>\[\]]+` token admitted neither, so every such method silently got no node, no edges, and no warning (#3217); so cached apex extractions re-run; a bash sourced script resolves a caller-defined variable base (`. "$ROOT/lib/x.sh"` where `$ROOT` is set in the sourcing script), fail-closed on unknown bases and `..`/out-of-root traversal (#5563); GitHub Actions workflow `run:` steps are parsed as bash so their script executions and `source` imports are extracted, with `${{ }}` expressions neutralized and non-bash shells/windows runners skipped (#5565); a Python function-local import inside a package `__init__.py` is no longer treated as a package re-export (#5647); and co-indexed symlink aliases keep source identities distinct from their resolved targets (#5617); so cached bash, GitHub Actions, Python and symlinked extractions re-run; prior (59): Bash extraction resolves more call/invocation forms: a `$(fn)` command substitution used as an argument or in a test is a call (#5569), a call written after a keyword that tree-sitter reads as a command name is recovered (#5576), a nested function's `defines` edge is attributed to its own file (#5577), the script-dir idiom `$(dirname "$0")/x.sh` (by path, through a shell runner, or written inline in a `source`) resolves to the file in the script's own folder (#5568, #5570, #5578), and a script invoked through a tracked directory variable or an extensionless shebang-backed shell script resolves, fail-closed on unknown bases and `..` traversal (#5597); a TypeScript call binds through a declared-typed property receiver (`deps.port!.inspect()`, #5586), a generic tagged-template call is recovered (#5591), and a local callable value and a returned factory method are represented and resolved instead of mis-bound (#5594); A C++ export-macro rewrite no longer fires inside a comment or a string/char/raw string literal (a `// ... class` comment before `DWORD Widget::run()` no longer blanks the return type and drops its `references` edge) (#5581); so cached bash, TypeScript and C++ extractions re-run; prior (58): Named TypeScript object type aliases now extract function-typed properties (`type Port = { cb: () => void }`) as members alongside method signatures (#5525), and a call through a local `const` bound to an explicitly-typed parameter property (`const a = ports.authority; a.m()`) resolves to the property type's exact method, including through closures (#5529); a C++ export/visibility macro leading a function or variable declaration (`MYLIB_API void f();`) is blanked (byte-length preserving) before parsing so the declaration and the members after it survive (#5550), and a `/* */` block comment inside a `#define` is blanked so the directive no longer derails the parse (#5551); a Markdown file's YAML frontmatter is folded into its AST cache key, so a frontmatter-only edit re-extracts instead of serving the stale body (#5480); and a Shopify theme is extracted into the graph — `.liquid` templates with their `render`/`include`/section references, `templates/*.json` wiring sections to blocks, and CSS classes, settings, custom elements and metafields, all gated to a theme root (layout/theme.liquid) so non-theme files are unaffected (#5553, #5554, #5555, #5557); so cached TypeScript, C++, Markdown and Shopify-theme extractions re-run; prior (57): A Rust `use` of a module path or a grouped `self` (`use krate::m::{self, X}`, `use crate::a::b`) resolves to the real module-file node (`m.rs`/`m/mod.rs`) instead of a sourceless bare-name stub, with external-crate paths still failing closed (#5398); a COBOL `PERFORM A THRU Z` links every paragraph in the range (not only the endpoints, and nothing outside it), a procedure copybook's own paragraphs and intra-copybook PERFORMs are extracted, and a `PERFORM` between a program and its copybook resolves cross-file, fail-closed on an unknown or ambiguous target (#5424, #5425, #5426); A C# call through a namespace-qualified receiver (`Acme.Audio.Mixer.Instance.Play()`, `Acme.Audio.Mixer.Reset()`, or a `var m = Acme.Audio.Mixer.Instance; m.Play()` chain, plus null-conditional forms) resolves through the named type the same way the short name under `using` already did (#5376), binding the exact namespace and failing closed on an unknown or ambiguous path (#5473); an extensionless TypeScript import of a declaration file (`./types/api`, or a tsconfig `paths` alias) resolves to the adjacent `.d.ts`/`index.d.ts` instead of a sourceless stub, with a real implementation file still winning the guess (#5472); a named TypeScript object type alias (`type Port = { read(): number }`, including an unqualified `Readonly<{...}>`) retains its method signatures as method nodes so a typed-receiver call resolves to them, while the signatures stay out of bare-call, static-call and module-symbol lookup (#5455); a Python function-local import's shadow now climbs every enclosing function scope, not just the nearest one, so a nested def whose own body has no import of its own still keeps a same-named bare call shadowed by an outer function's import instead of wrongly falling back to an unrelated same-named module-level twin; a directly enclosing class body's own import still does not shadow its methods, matching real closure scoping (#5421's deep, nested closure follow up); so cached C#, TypeScript, Python, Rust and COBOL extractions re-run; prior (56): A Python function-local import (`from m import x`, `import x`) binds `x` only inside the function that imports it: a bare `x()` call in that body no longer binds to an unrelated same-named module-level function or class elsewhere in the file, and that binding no longer leaks into a sibling function at the same scope that calls a same-named name (#5421); so cached Python extractions re-run; prior (55): A Python call made through a function parameter (the enclosing function's own parameter, or one captured from an outer function) is no longer bound to a module-level definition of that name, since the parameter is a runtime callback with an unknown target (#5418); so cached Python extractions re-run; prior (54): A Python call to a name that a lambda parameter shadows is no longer bound to a module-level definition inside the lambda body, scoped to that body only (#5417); a Go selector resolves against its visible lexical binding before a same-named import, so a local that shadows an imported package name binds to the local's type member and an unknown local does not resolve as a package (#5411); and a COBOL `GO TO` emits a `calls` edge (`context=go_to`) to the paragraph it jumps to, fail-closed on an unknown target (#5423); so cached Python, Go and COBOL extractions re-run; prior (53): A C# local, parameter or field named `partial`, `required`, `async`, `nint`, `nuint` or `with`, which tree-sitter-c-sharp 0.23.5 reads as its keyword where a statement starts with it (`partial |= x;`, `required.Add(1);`) or in `var with = 1;`, is rewritten to `@name` before parsing (byte-length preserving, only where the parse needs it), so the statement is no longer an ERROR and the enclosing type and the members after it are no longer dropped (#5043); so cached C# extractions re-run; a C call through a struct function-pointer field (`ops->run()`, `ops.run()`) no longer binds to a same-named free function, since the field name is no evidence of the pointer's runtime target and the guessed edge was false (#5410); so cached C extractions re-run; prior (52): An Objective-C method whose name folds onto a sibling's id within one @interface/@implementation/@protocol (a leading/trailing `_` as in `-setup`/`-_setup`, or a case-only difference) gets a distinct salted node id instead of overwriting it, matching the salting already done for Rust/C#/Java/Swift; the @interface declaration and @implementation definition of one method still share a single node (#5390); so cached Objective-C extractions re-run; prior (51): A bash `source` line or script invocation whose path resolves outside the scan root, including any UNC path (\\host\share, //host/share), is no longer stat-ed or turned into an edge, so a hostile corpus can no longer coerce an outbound SMB authentication probe on Windows (GHSA-g6c9-j4vm-mwq4); so cached bash extractions re-run; a Rust impl-block method, associated const or static whose name folds onto a sibling's id (`fn foo`/`fn _foo`, `fn e`/`fn E`) gets a distinct salted node id instead of overwriting it (#5380); so cached Rust extractions re-run; a C# call through a static member of a type (`Audio.Instance.Click()`, `Audio.Instance?.Click()`, or `var a = Audio.Instance; a.Click()`) resolves through the member's declared type, stamped as a `receiver_chain`/`receiver_var_chain` on the raw call (#5376); so cached C# extractions re-run; a PHP file keeps every call site to one callee (the build folds repeats into `also_seen`), a `$this->m()` call binds through the enclosing class, and a scoped call looks its method up the `inherits` chain (#5362); so cached PHP extractions re-run; prior (50): A Kotlin member call on a receiver whose type is declared (parameter, property, `val x: T` or `val x = T()`) binds to that type's method instead of the last same-named method in the file, and carries `kotlin_receiver_type` so the cross-file pass resolves it (#5355); a Java field or class annotated with Lombok `@Getter` gets a synthesized `getX()`/`isX()` getter node so `obj.getX()` resolves to it as javac would, respecting `AccessLevel.NONE` and not duplicating a hand-written getter (#5148); and a PostgreSQL PL/pgSQL routine body the grammar only parses through ERROR recovery (`RETURN QUERY SELECT ... FROM t`) has its table reads recovered instead of dropped (#5349); a T-SQL procedure header the grammar only partly parses yields a single routine node instead of a duplicate under the misread name (#5236); a VB.NET method declared after a multi-line string literal is kept by reparsing with multi-line strings flattened first (#5320); a C++ `std::`-qualified type reference gets its own sourceless stub instead of being rewired onto a same-named project symbol (#5219); and a Python `import mod` from a `sys.path.insert` directory binds `mod.func()` to the function node (#5253); so cached Kotlin, Java, SQL, VB.NET, C++ and Python extractions re-run; prior (49): Members or functions of one scope whose names differ only by a leading/trailing `_` (or a Scala `_=` setter, or a Ruby/Elixir `!`/`?` suffix) or only by case get distinct node ids, the one public name keeping its plain id and the twins salted, as already done for Python/C#/Java/PHP: now in Ruby methods including inside `class << self` (`_read_attribute`/`read_attribute`, `_where!`/`where!`, #5292), Lua table-field functions (`M._load`/`M.load`, `Runner:_start`/`Runner:start`, #5294), Scala members including getter/setter pairs and companion objects (`_enter`/`enter`, `size`/`size_=`, `forEach`/`foreach`, #5296) and Elixir defs (`_name`/`name`, `get`/`get!`, `__schema__`/`schema`, #5298); and a Rust prelude trait's type argument (`Celsius` in `impl From<Celsius>`) is read as a generic-argument reference rather than mistaken for the trait itself (#5332); a Ruby method written inline after an access modifier (`private def validate`) keeps its class membership instead of becoming a file-level function (#5310); a Swift call that is the last operand of an operator expression (`base + bonus()`) and a Kotlin call under a prefix operator (`!isEmpty()`) are extracted instead of dropped (#5311, #5312); and a VB.NET parameter with a default value is counted as Optional in any modifier order (`ByVal Optional x = 0`), correcting its arity (#5320); a Ruby `include`/`prepend`/`extend` written inside a `class << self` block emits its `mixes_in` edge (#5317); a Python class with a parameterized base (`class C(Base[T])`) emits the `inherits` edge to the base and is walked for inherited calls instead of being treated as opaque (#5318); and a tsconfig `extends` and exact `paths` mapping resolve to the real scanned config/file instead of a dangling stub (#5223); so cached Ruby, Lua, Scala, Elixir, Rust, Swift, Kotlin, VB.NET, Python and TypeScript-config extractions re-run; prior (48): A Go same-package member call types its receiver by a bare name scoped to the caller's own package instead of matching that name against every package in the corpus, so two packages each declaring a type with the same name (e.g. `alpha.Service` and `beta.Service`) keep their own same-file member calls instead of both losing them to a corpus-wide ambiguity bail (#5242); each Java overload gets its own node keyed by arity and erased signature (with generic bounds erased per scope), and the `affected` override-matching is made arity-aware so a split `run(int)` is not tied to a supertype `run()` by label alone (#5251); a JS `this.x = function(params){}` member's own params and enclosing-bound names shadow outer names, so an argument-position param no longer fabricates a false `indirect_call` to a same-named corpus function (#5241); a C/C++ directory-qualified angle include `<dir/header.h>` resolves to the local file and standard-library headers are kept off the alias index (#5218); and a SQL table named with non-ASCII letters that the grammar collapses no longer mints an empty-id node or an edge to an empty id (#5250); a Pascal unit the tree-sitter grammar cannot parse end to end is recovered through a byte-length-preserving masked retry (escaped string literals and compiler directives) instead of yielding no nodes (#5264), and the Pascal extractor now records unit-level global variables and a qualifier on unresolved qualified raw_calls so a call through a global object variable (`DM.Open`, the Delphi data-module idiom) resolves to the variable's type member (#3101); so cached Go, Java, JS/TS, C/C++, SQL and Pascal extractions re-run; prior (47): A JS/TS name bound in an enclosing scope and captured into a tracked nested closure no longer fabricates a false `indirect_call` to a same-named corpus function (#5217); a T-SQL procedure that parses structurally (not via ERROR recovery) keeps its INSERT/UPDATE/DELETE/SELECT INTO writes (#5146); and an Oracle `CREATE PACKAGE [BODY]`'s member procedures and functions, and their table reads/writes, are recovered instead of yielding only a file node (#5168); and nested types get owner-qualified ids so same-named nested types under different owners no longer collide into one node, with qualified calls (`Outer.Inner.m()`, `Outer::Inner::m()`) resolving through the owner chain (#5185); so cached JS/TS, SQL and nested-type (C#, Java, Scala, C++, TS) extractions re-run; prior (46): A non-UTF-8 C# file with any preprocessor directive is decoded (Windows-1252/UTF-16, #4145) before the directive blanking of #5003 instead of being parsed as raw bytes, so its non-ASCII identifiers are no longer cut short and later members are no longer dropped (#5194); a C# explicit interface implementation (`void IFoo.Bar()`) is kept out of overload binding and gets a distinct node id so it no longer collapses with a public `Bar` overload and calls dispatch to the right member (#5193); and members whose names differ only by a leading/trailing `_` (or `~`, or by case) get distinct node ids in Kotlin (#5206), Swift (#5204), Dart (#5200) and C++ (including constructor `Foo` vs destructor `~Foo`, #5202), as already done for Python/C#/Java/PHP; a variadic parameter (`xs ...T`, `T... xs`, `params T[]`, `T*`, `...$xs`) references its element type in Go, Java, C#, Scala and PHP (#4638); and a Dart legacy typedef that returns a function type (`typedef int Function(int) Make();`) is named by its own declared name instead of `Function` (#4641); so cached C#, Kotlin, Swift, Dart, C++, Go, Java, Scala and PHP extractions re-run; prior (45): A C# field or primary-constructor parameter whose type name does not start with a capital (`_Pair`, `pair`, `bool`) is recorded in the receiver table, and a member call on a receiver that no local, parameter, field or property declares carries `receiver_undeclared`, so `_Pair.Make()`/`pair.Create()` bind as static calls (#5174); a Java call through a class-qualified static field (`Service.INSTANCE.get()`) resolves via the field's declared type, recorded in a static-field type table (#5149); and a SQL routine body preserves comma joins and keeps a `@dblink` suffix distinct, an unparsed derived table's alias is no longer read as a table, and Oracle `[NON]EDITIONABLE` PROCEDURE/FUNCTION/TRIGGER DDL is recovered instead of yielding only a file node (#5169, #5147, #5167); so cached C#, Java and SQL extractions re-run; prior (44): A folded C++ parameterless member records its `definition_file` anchored to the source root instead of a cache-root-relative `../`-walk; a PHP route closure takes its path only from the arguments before it, so a string argument after the closure no longer becomes the route's path or leaks into an enclosing group's prefix (#5135); two module-level declarations in one file differing only by a leading/trailing `_` keep distinct ids (the first keeps the plain id, the rest are salted) across JS, TS, C, C++, PHP, Ruby, Kotlin, Swift and Lua (#2810); PHP methods of one class/trait/interface/enum differing only by a `_` keep distinct ids (#5137); and Java members differing only by a `_` or only by case keep distinct ids (#5151); so cached C++, PHP, Java and module-level-id extractions re-run; prior (43): A dotted Python subscript annotation (`mod.MyBox[Foo]`) walks its value once as the type, not again as its own generic argument, so the false `generic_arg` reference no longer replaces the real `parameter_type`/`return_type` edge, a C++ plain class/struct forward folds into its unique exactly-qualified definition when one file reaches the other through unconditional exact quoted includes, and a parameterless member declaration folds into its proven out-of-line definition by matching return type/qualifiers, with per-node `_cpp_member_records`/`_cpp_class_kind` facts persisted (#5117); a C++ member receiver resolves through a scoped type alias (`using Alias = ns::Type;`) and through inherited fields/methods, with forward-declared pointee types completed at the use site via a lexical-scope lookup, fail-closed on ambiguous/virtual/diamond bases (#5118); and a C++ out-of-line template member keeps its proven primary-template owner while calls in a `#if`-guarded initializer or argument list are recovered from byte-preserving branch views, with dependent receivers left unresolved (#5115); so cached Python and C++ extractions re-run; prior (42): A bare, unqualified free-function mention in a Markdown document (`token` in prose, no `()` and no namespace) binds to a same-named function only when the defining file, or another symbol from it, is cited within the heading's section chain, instead of matching any same-named callable anywhere in the corpus; reference-style links (`[text][label]`) resolve at the use site (#4804, #4806); and a C# classic extension-method call (`x.Foo()` where `Foo` is a `static ... Foo(this X x, ...)`) binds to the extension's declaration through a post-nominal additive pass, gated to a visible namespace, a matching `this` type and a unique applicable method, with a BCL deny-list and fail-closed on ambiguity or an instance-method shadow (#4828); so cached Markdown and C# extractions re-run; prior (41): A C++ member-call chain routed through class fields declared in other headers (`client.actions->Execute()`, with value `.`, raw-pointer `->` and single-arg `unique_ptr`/`shared_ptr` receivers) resolves to the field type's member across the include set, gated to a unique type and member and fail-closed otherwise, and class fields are persisted on the node (#5098); and a Markdown code span naming an uppercase `\`-namespace class (`\Foo\Bar`, `App\API`) or a type-qualified method call (`Type::member()`) is kept as a symbol mention instead of being dropped, while a non-call `Type::CONST`/`Type::class` stays dropped (#5093); so cached C++ and Markdown extractions re-run; prior (40): Solidity members, free functions and types whose names differ only by a leading `_` (or by case) in one scope (`_grantRole(bytes32,address)` / `grantRole(bytes32,address)`) get separate node ids: the one public name keeps its id and the others are salted, as in Python and C# (#3302, #4415), so the `_` function no longer vanishes and its calls stop landing on its twin (#5027); a Solidity call on a receiver of a contract or interface type (`IERC20 token; token.transfer()`, `IERC20(a).transfer()`, `token().balanceOf()`) binds by name and arity through that type's linearization to the type's own member instead of producing no edge, gated to a single visible contract/interface and fail-closed on an unknown or ambiguous type (#5060); a Solidity call attached by a `using A for T` directive (`using SafeCast for uint256; x.toUint48()`) binds to the library or free function it attaches, matched by the receiver's type and an arity one greater than the call (the receiver), fail-closed when the type is unknown or two functions fit (#5062); a C# constructor (instance, static or primary) is its own node owned by its type through a `method` edge, its body and `: base(...)`/`: this(...)` calls credited to it, and `new X(...)`/`: base`/`: this` additively link the arity-correct overload (#5054); and a C# call inside a property/indexer accessor, expression body, operator or conversion is credited to that member (an indexer is a `this[]` node, an operator a `.operator +()` node) instead of being lost (#5056), so cached Solidity and C# extractions re-run; prior (39): A Markdown code span written as a backslash namespace (`\Foo\Bar`) or a type-qualified member (`Type::member`) is recognised as a symbol mention and emits a `ns_qualified` raw_call (#4610, #4695), so cached Markdown extractions re-run; prior (38): C# preprocessor directives and `#if` branches that would derail tree-sitter-c-sharp are blanked before parsing (byte-length preserving, so lines and columns do not move), so a directive no longer closes the enclosing class early and drops later members or calls (#5003); a Solidity library call (`Lib.f()`, including an aliased import), and an `emit`/`revert`/`require` naming a declared event or error, link to the member they name instead of producing no edge, resolved only when a single visible type and a unique name/arity member match (#5001, #5005); and a YAML `<<` merge sequence gives the earlier anchor precedence for a duplicated key, matching the merge spec and PyYAML, so the winning key carries its correct source line (#4995); so cached C#, Solidity and YAML extractions re-run; prior (37): Solidity `import "../x/Y.sol"` resolves the `..` to the real file instead of a dangling stub that kept the importer's own folder (#4985); a Python module-level singleton (`g = Service()` then `g.method()`) resolves its member calls through the instance's type, gated by an exact-spelling and lexical-shadow guard (#4972); Kotlin resolves a call to an overloaded method and attributes calls inside an `init {}` block to the class, and a bare call no longer binds to a class the caller cannot reach (#4935, #4956); a Go same-file member call resolves through the receiver's type instead of a declaration-order-dependent same-named method (#4962, #4966); a Go member call on a receiver typed from another package (`pkg.T`) binds only to the `T` declared at the path the file imports `pkg` from (#3368, #4853); and a Go interface method call additively dispatches to the interface's implicit implementers (#4934), so cached Solidity, Python, Kotlin and Go extractions re-run; prior (36): C++ extraction changes: a type-alias reference (`using Foo = Bar;` then `Foo x;`) binds by exact spelling so it no longer loses to a same-normalized function, and a salted alias keeps its own `contains` edge (#4951); a member call `x.m()` binds by the receiver's type, now typed from parameters and class fields and not just locals, with untyped receivers kept bound in-file (#3215, #4946); an out-of-line/split-header definition attaches to the unique owner whose class file is in its include set via a `_cpp_qualified` identity marker, instead of file-containing or cross-binding to an unrelated same-named function (#4916, #4920); and a local callable value (a lambda or `std::function` local) is kept out of global call resolution by byte-range binding lifetimes so it no longer mints a spurious INFERRED call to a same-named global (#4917, #4921), so cached C++ extractions re-run; prior (35): A Rust module-qualified call like `crate::b::helper()` resolves to the function it names via qualifier-verified cross-file resolution, kept inside the caller's crate and out of local names (#2135, #4944); a Rust call written inside an expression macro's arguments (`println!`, `vec!`, ...) is linked, with a parsed call winning the dedupe (#4945); and cache keys keep their written case (file I/O through os_long_path, cache identity via normpath not normcase, and the digest salt no longer lowercased) so README.md and readme.md stop sharing one digest on a case-sensitive filesystem, which also changes the salt digest for any relative path carrying an uppercase char (#4925, #4937), so cached Rust extractions and any uppercase-path cache entries re-run; prior (34): A bare call inside a Python method no longer self-binds to a same-named method, so it resolves to the imported/module function instead (#4933); a Go method value reached through a receiver field is linked as an indirect_call (#4931); and a Go package-level `var` initialiser references the types it names (#4932), so cached Python and Go extractions re-run; prior (33): A Scala `extension (x: T)` method is scoped to its receiver type T (#2044, #4856); and a Terraform node carries its original scope so ids stay portable when the cached project is moved to a new directory (#4858, #4861), so cached Scala and Terraform extractions re-run; prior (32): A type and a function whose names differ only in case get separate node ids (#4904, #4908); and a PHP `Scope::MEMBER` access in a class-level initializer (const value, property/parameter default) emits a references_constant edge (#4648, #4895); R `setClass`/`setRefClass` `contains=` superclasses get inherits edges (#4902); an Elixir bare call resolves to the caller's own module first (#4900); a Dart mixin `on A, B` clause resolves every constraint (#4899); and a Fortran derived-type `extends` emits an inherits edge (#4897), so cached extractions for those languages re-run (#4904); Go credits a call in a package-level `var` initialiser (and its closures) to the file node (#4867); a Go method value passed as an argument is linked as an `indirect_call` (#4868); a Go receiver's field whose struct is declared in a sibling file of the same package is typed so its member calls resolve (#4866); and a Python dispatch table's `module.func` values resolve to the referenced functions as `indirect_call`s (#4773), so cached Go and Python extractions re-run; prior (30): File and per-declaration ids are kept distinct so a top-level declaration sharing the file's name is not dropped (#4854); a SystemVerilog `function new(...)` constructor gets its own node, `method` edge and parameter refs (#4848); a Go `var x = T{}`/`var x = &T{}` types `x` as `T` for receiver resolution like `x := T{}` (#4843); a PowerShell `using module`/`using assembly` name drops its file extension (#4847); a Solidity free-function `using {a, b} for T` set emits `uses` edges (#4846); a CommonLisp forward-referenced superclass binds to its local node instead of a sourceless stub (#4845); and Pascal `inherited`/`inline` form component blocks are recognised so later `object` blocks keep their parent (#4844), so cached extractions across those languages re-run; prior (29): OCaml `and`-chained module/class bindings are all walked (only the first was, so later bindings were silently dropped, #4822), and a SystemVerilog class `task` method is modeled like a `function` one with its own node and parameter refs while its task-locals no longer leak as class fields (#4774), so cached OCaml and Verilog/SystemVerilog extractions re-run; prior (28): Markdown ATX headings parse per CommonMark (closing `#` runs dropped, 0-3 space indent, hash-only lines mint no node, #4790) and fenced code blocks are tracked by CommonMark rules so headings inside fences stop leaking (#4787); YAML keys carry their written spelling and real line and `on`/`off`/`yes`/`no` keys no longer fold to booleans (#4784); rationale labels redact more credential shapes before caching (#4647); Razor `@implements` interface edges are extracted (#4820); aliased Terraform providers get their own node and `provider =` refs resolve (#4819); COBOL paragraphs after a nested `END PROGRAM` reattach to the enclosing program (#4824); Blade `wire:click` binds the bare method name (#4823); a Pascal record is a type with its own methods (#4825); VB.NET operator declarations are extracted as members with their bodies walked (#4821); and a Fortran call resolves to the subroutine it names (#4795), so cached Markdown/YAML/rationale/Razor/Terraform/COBOL/Blade/Pascal/VB.NET/Fortran extractions re-run; prior (27): VB.NET external namespace/type stubs now carry a `source_file` sentinel (#4725); Python member calls resolve through injected fields and method-result types (#4726); a Rust `use` is scoped to the crate it names (#4699), so cached VB.NET/Python/Rust extractions re-run; prior (26): Zig no longer crosses a call between a method and a same-named free function (#4755), and a Dart unnamed `extension on T` is detected (#4741), so cached Zig and Dart extractions re-run; prior (25): Python/Go/C++/Rust explicit type aliases (and Rust `union` items) are extracted as type nodes so references resolve instead of minting sourceless stubs (#4578/#4579/#4580/#4581); each C# method overload gets its own node bound by arity (#4584); a package.json dependency's manifest entry links to its ref node (#4569), so cached extractions re-run; prior (24): Objective-C `NS_CLOSED_ENUM` declarations are extracted as enums like `NS_ENUM` (#4705), and a `CREATE TABLE` whose column default the SQL grammar rejects (MySQL `DEFAULT current_timestamp()`) is recovered from its ERROR node (#4613), so cached ObjC and SQL extractions re-run; prior (23): `.yaml`/`.yml` files are structurally extracted (keys as nodes, config-vs-data gated) and reclassified from document to code (#2214), so cached YAML re-extracts; prior (22): SQL labels drop T-SQL brackets and routine bodies emit `reads_from`/`writes_to` (#4635), and a `GO` batch separator ends a statement (#4651), so cached `.sql` extractions re-run; prior (21): a CommonJS `const X = require('./m')` binding no longer mints a module-scope node that shadows the class the required file exports, so `new X()` resolves to the required declaration (#4621); prior (20): Obsidian `[[wikilink]]` targets that start with the scan root's own folder names now resolve to the real page (#4559), so cached markdown extractions re-run; prior (19): Dart `typedef` declarations are extracted as aliases (not variables of type `typedef`); C++ Metal/CUDA GPU qualifiers no longer mint sourceless god nodes (#4550); a `.h` header containing `extern "C"` routes to the C++ extractor; prior (18): Kotlin `typealias` (#4553), C# `delegate` (#4552), and Swift `macro` declarations (#4551) are now extracted so references stop minting sourceless stubs; Rust `use` rooted at a `mod` declared in the same scope carries `_rust_use_name` (#4564); prior (17): Python pytest-fixture markers (`_py_fixture`/`_python_fixture_param`, #4332) and module-level class-id collision salting (#2810); TS `this.field` typed from any method incl. static (#4473); Solidity callables carry `metadata.arity` + inherited-call/`super`/modifier raw calls (#4379); Go type-decl and Rust file-item case-distinct node ids (#4444); prior (16): Rust `use` edges carry the imported name as written (`_rust_use_name`, #4439); (15): Go generic receiver types normalized (`Box[T]` -> `Box`) so methods attach to the type node; prior (14): C# receiver resolution for nameless/`new X()`/`foreach` receivers (defer + receiver-chain markers) and `_`/case-distinct node ids (underscore-salted); prior (13): Kotlin/Scala/C++/Swift generic & template type params no longer mint sourceless stubs; Objective-C NS_ENUM/NS_OPTIONS extraction and `_callable`/`_callable_class` markers; Go and PHP receiver-typed member calls park cross-repo (`go_type_table`/`php_type_table`, receiver fields); prior (12): Java inherited-supertype (`receiver_unbound`) and chained/new/cast receiver typing (`java_receiver_chain`, `_java_ret`); C/C++ quoted cross-directory include provenance (`include_kind`); JS external imports anchored to the package, not the path leaf; prior (11): Python property-accessor decorators / `Self`, Swift `Self`, Go generic type params, Python forward type-hint file node, PowerShell dot-source, C# verbatim-interpolated string recovery; (10): C# partial types carry `type_path`; (9): Python property-read raw calls and `_py_property` nodes; (8): Rust `use`-group per-binding edges; (7): Python opaque-base/super(args) markers + nested-class enclosing ids.


# Per-process memo: distributions() scans site-packages metadata, which is
# far too expensive to redo on every cache_dir() call during a run.
_GRAMMAR_FINGERPRINT_CACHE: "str | None" = None


def _grammar_fingerprint() -> str:
    """Short stable fingerprint of the installed tree-sitter grammar set.

    AST output depends on the grammar packages, not just graphify's own
    version: upgrading ``tree-sitter-swift`` changes what the extractor
    produces for the same file, so the cache namespace must change too,
    otherwise stale pre-upgrade extractions are served indefinitely
    (#4236). Covers the ``tree-sitter`` runtime, every ``tree-sitter-*``
    distribution, and bundled packs like ``tree-sitter-language-pack``."""
    global _GRAMMAR_FINGERPRINT_CACHE
    if _GRAMMAR_FINGERPRINT_CACHE is not None:
        return _GRAMMAR_FINGERPRINT_CACHE
    parts: list[str] = []
    try:
        from importlib.metadata import distributions

        for dist in distributions():
            try:
                name = (dist.metadata.get("Name") or "").lower()
            except Exception:
                continue
            if name == "tree-sitter" or name.startswith("tree-sitter-") or name.startswith("tree_sitter"):
                parts.append(f"{name}=={dist.version}")
    except Exception:
        _GRAMMAR_FINGERPRINT_CACHE = "unknown"
        return _GRAMMAR_FINGERPRINT_CACHE
    if not parts:
        _GRAMMAR_FINGERPRINT_CACHE = "none"
        return _GRAMMAR_FINGERPRINT_CACHE
    digest = hashlib.sha256(";".join(sorted(parts)).encode("utf-8")).hexdigest()
    _GRAMMAR_FINGERPRINT_CACHE = digest[:12]
    return _GRAMMAR_FINGERPRINT_CACHE

# Version dirs already swept this process — cleanup runs once per (base, version).
_cleaned_ast_dirs: set[str] = set()

# Cache directory already computed+created this process, keyed by (cwd,
# GRAPHIFY_OUT, root, kind, namespace). Every load_cached()/save_cached() call
# asks for it; before this memo each call paid Path(root).resolve() plus a
# mkdir, which on Windows was most of a cold load_cached() pass once the
# content read itself had been eliminated. The key carries every input
# (including the AST version/schema/grammar namespace), so a cwd, output-dir or
# version switch in a long-lived process cannot reuse a stale path.
_CACHE_DIR_MEMO: dict[tuple[str, str, str, str, str], Path] = {}


def _cleanup_stale_ast_entries(ast_base: Path, current_dir: Path) -> None:
    """Remove AST cache entries left behind by other graphify versions or
    grammar sets.

    Sweeps sibling ``v*/`` directories and unversioned ``*.json`` entries
    (the pre-versioning layout) under ``cache/ast/``. Best-effort: failures
    are ignored, stragglers are retried on the next run.
    """
    key = str(current_dir)
    if key in _cleaned_ast_dirs:
        return
    _cleaned_ast_dirs.add(key)
    if not ast_base.is_dir():
        return
    import shutil

    for child in ast_base.iterdir():
        if child == current_dir:
            continue
        try:
            if child.is_dir() and child.name.startswith("v"):
                shutil.rmtree(child, ignore_errors=True)
            elif child.suffix == ".json":
                child.unlink()
        except OSError:
            pass


# Semantic cache entries are LLM output, so they depend on the extraction prompt
# that produced them, not just on file contents. Keying purely on content means a
# release that changes the prompt keeps replaying entries from the older prompt on
# every unchanged file, silently mixing extraction vintages in one graph (#1939).
# Versioning them by package version (as the AST cache does) would re-bill LLM
# extraction on every patch release — the reason #1252 deliberately left them
# unversioned. Fingerprinting the prompt itself keeps both properties: entries
# survive releases that don't touch the prompt, and invalidate only when it
# actually changed. Entries live under cache/semantic/p{fingerprint}/ when the
# caller supplies its prompt; callers that don't keep the historical flat layout.
_PROMPT_FP_LEN = 12

# Count of pre-fingerprint (flat-layout) entries served this process, so
# check_semantic_cache can report N to the user (#1939).
_legacy_semantic_hits = 0

# Count of cache entries that failed to parse as JSON this process. A corrupt
# entry is not a miss: left in place it fails on every future run, silently
# re-extracting (and, for semantic kinds, re-billing) the file forever. The
# counter lets check_semantic_cache surface one aggregate warning (#2405).
_corrupt_cache_entries = 0

# Prompt-file fingerprints already computed, keyed by (path, size, mtime_ns) —
# the same stat signature the hash index uses. check_semantic_cache resolves the
# prompt once per FILE in the corpus, so without this a 500-doc run re-reads and
# re-hashes the same spec 500 times (and warns 500 times when it is unreadable).
_prompt_fp_cache: dict[tuple, str] = {}


def prompt_fingerprint(prompt: "str | Path") -> str:
    """Return a short stable fingerprint of an extraction prompt.

    ``prompt`` is either the prompt text itself (the Python extraction path owns
    its system prompt, :func:`graphify.llm._extraction_system`) or a Path to the
    prompt file an agent loaded (the skill path's
    ``references/extraction-spec.md``).

    Line endings and trailing whitespace are normalized before hashing: the same
    spec file checked out with CRLF on Windows must not fingerprint differently
    from the LF checkout that wrote the cache, or every Windows run would look
    like a prompt change and re-bill extraction.
    """
    if isinstance(prompt, Path):
        text = prompt.read_text(encoding="utf-8", errors="replace")
    else:
        text = prompt
    normalized = "\n".join(
        line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ).strip()
    return hashlib.sha256(normalized.encode()).hexdigest()[:_PROMPT_FP_LEN]


def _resolve_prompt_fp(prompt: "str | Path | None" = None,
                       prompt_file: "str | Path | None" = None) -> str | None:
    """Fingerprint the caller's extraction prompt, or None when it supplied none.

    ``prompt`` is prompt TEXT; ``prompt_file`` is a path to a file CONTAINING the
    prompt. They are separate parameters rather than one overloaded argument
    because the skill-driven callers are markdown snippets an agent copies with a
    path substituted in — passing that path as ``prompt`` would hash the path
    string itself, yielding a fingerprint that is stable, plausible, and tracks
    nothing about the prompt. A silent wrong fingerprint is the exact failure
    class #1939 is about, so the two are not inferred from each other.

    Best-effort: an unreadable ``prompt_file`` falls back to the flat, unattributed
    layout rather than failing the run — a cache is never worth aborting an
    extraction over. It warns rather than falling back quietly, because that
    fallback silently restores the very behavior this fixes, and the skill-side
    caller substitutes this path by hand.
    """
    memo_key = None
    if prompt_file is not None:
        prompt = Path(prompt_file)
        try:
            st = prompt.stat()
            memo_key = (str(prompt), st.st_size, st.st_mtime_ns)
            if memo_key in _prompt_fp_cache:
                return _prompt_fp_cache[memo_key]
        except OSError:
            pass  # unreadable — fall through to the warning below
    if prompt is None:
        return None
    try:
        fp = prompt_fingerprint(prompt)
        if memo_key is not None:
            _prompt_fp_cache[memo_key] = fp
        return fp
    except (OSError, UnicodeError) as exc:
        warnings.warn(
            f"could not read extraction prompt {str(prompt)!r} ({exc}); semantic cache "
            "entries cannot be attributed to a prompt version and fall back to the "
            "unversioned layout, so this run may replay entries from an older "
            "extraction prompt (#1939).",
            RuntimeWarning,
            stacklevel=3,
        )
        return None


# A frontmatter delimiter is a whole line of exactly three dashes (optional
# trailing whitespace). Substring checks like startswith("---") /
# find("\n---") also match `----` thematic breaks and `--- text` prose,
# silently dropping everything above them from the hash (#1259).
_FRONTMATTER_DELIM = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)


def _body_content(content: bytes) -> bytes:
    """Strip YAML frontmatter from Markdown content, returning only the body."""
    text = content.decode(errors="replace")
    opener = _FRONTMATTER_DELIM.match(text)
    if opener is None:
        return content
    closer = _FRONTMATTER_DELIM.search(text, opener.end())
    if closer is None:
        return content
    # Slice right after the closing `---` (not after its line) so the output
    # stays byte-identical with the historical implementation for well-formed
    # frontmatter -- existing semantic-cache hashes must not churn.
    return text[closer.start() + 3:].encode()


# Stat-based index: maps absolute path → {size, mtime_ns, indexed_at_ns, ...}.
# Loaded once per process, flushed via atexit. Skips full file reads when
# size+mtime_ns are unchanged — same trade-off as make(1).
# Correctness risks: `touch` causes a harmless extra re-hash. Same-size edits
# inside one mtime tick used to return the PREVIOUS content's digest; the
# racily-clean guard below closes that hole (see _stat_sig_fresh).
# `graphify extract --force` / `graphify update --force` (or GRAPHIFY_FORCE=1)
# skip the cache reads and re-dispatch everything when needed (#1894).
_stat_index: dict[str, dict] = {}
_stat_index_root: Path | None = None
# Key anchor for the ON-DISK index (#2199): the first caller's key-root, i.e.
# the corpus. Distinct from _stat_index_root, which is the cache-FILE location
# (cache_root, #1774) — the two differ under --out and must not be conflated.
_stat_index_anchor: Path | None = None
_stat_index_dirty: bool = False
_stat_index_atexit_registered: bool = False
# The resolved on-disk path for the CURRENTLY bound root, captured at bind
# time (#3989). A mid-process root switch must flush the OUTGOING root to
# the file it was actually loaded from, not wherever the live _GRAPHIFY_OUT
# happens to point by the time the switch is detected — a caller following
# the documented one-root-per-call pattern (set _GRAPHIFY_OUT, then call)
# has already moved it on to the NEW root before the switch is noticed.
_stat_index_path: Path | None = None


# Filesystem mtime granularity, in nanoseconds. A stat signature only proves a
# file is unchanged when the clock that stamped its mtime is finer-grained than
# the interval between two writes — which is false almost everywhere: NTFS
# advances mtime on the ~15.6 ms system tick, FAT/exFAT on 2 s, and Linux
# stamps from the coarse (jiffies) clock even though ext4 stores nanoseconds.
# 2 s is the conservative default that covers all of them. It costs nothing in
# practice: only files modified within the last 2 s lose the fastpath, and in a
# real corpus those are exactly the handful of files that changed and have to be
# read anyway. Override with GRAPHIFY_MTIME_GRANULARITY_MS (0 disables the
# guard and restores the pre-fix behaviour).
_MTIME_GRANULARITY_NS = 2_000_000_000


def _mtime_granularity_ns() -> int:
    """Return the assumed filesystem mtime granularity in nanoseconds.

    Read fresh on every call so the env var can be set after import (and so
    tests can flip it without reloading the module).
    """
    raw = os.environ.get("GRAPHIFY_MTIME_GRANULARITY_MS", "").strip()
    if raw:
        try:
            ms = float(raw)
        except ValueError:
            return _MTIME_GRANULARITY_NS
        if ms >= 0:
            return int(ms * 1_000_000)
    return _MTIME_GRANULARITY_NS


def _stat_sig_fresh(entry: object, st: "os.stat_result") -> bool:
    """True if ``entry`` provably describes the file's CURRENT content.

    Beyond matching (size, mtime_ns), the entry must be *racily clean* in git's
    sense: we must have read the content strictly after the file's mtime tick
    had already closed. Otherwise a write that landed between our read and the
    end of that tick would have left mtime (and, for a same-length edit, size)
    untouched, and the stored digest would describe content that is no longer
    on disk.

    ``indexed_at_ns`` is the wall clock captured immediately BEFORE the content
    was read. Requiring ``mtime + granularity <= indexed_at`` means any later
    write necessarily lands in a new tick and so changes mtime, making it
    visible to the next signature comparison.

    Entries written by an older graphify carry no ``indexed_at_ns``; they are
    treated as untrusted (one re-read each), and gain the field when rewritten.
    """
    if not isinstance(entry, dict):
        return False
    if entry.get("size") != st.st_size or entry.get("mtime_ns") != st.st_mtime_ns:
        return False
    indexed_at = entry.get("indexed_at_ns")
    if not isinstance(indexed_at, int):
        return False
    return st.st_mtime_ns + _mtime_granularity_ns() <= indexed_at


def _stat_entry_for(abs_key: str, st: "os.stat_result", observed_at_ns: int) -> dict:
    """Get-or-reset the index entry for ``abs_key`` and stamp when it was read.

    Reuses the existing dict when the stat signature still matches, so
    co-located values (other salts' digests, ``word_count``) survive; resets it
    otherwise, so a stale ``word_count`` cannot outlive the content it counted.

    ``observed_at_ns`` must be the clock reading taken *before* the content was
    read — see :func:`_stat_sig_fresh` for why the ordering matters.
    """
    entry = _stat_index.get(abs_key)
    if (not isinstance(entry, dict)
            or entry.get("size") != st.st_size
            or entry.get("mtime_ns") != st.st_mtime_ns):
        entry = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        _stat_index[abs_key] = entry
    entry["indexed_at_ns"] = observed_at_ns
    return entry


def _stat_key_to_relative(key: str, anchor: Path) -> str:
    """Return ``key`` as a forward-slash relative path from ``anchor``.

    Local duplicate of :func:`graphify.detect._to_relative_for_storage` —
    detect imports cache, so cache cannot import detect without a cycle
    (and pulling detect in during the atexit flush would be fragile).
    Out-of-anchor and already-relative keys pass through unchanged, and
    ``..``-escaping relpaths are rejected (kept absolute), mirroring the
    manifest's portability rules.
    """
    p = Path(key)
    if not p.is_absolute():
        return key
    try:
        rel = os.path.relpath(p, anchor)
    except (ValueError, OSError):
        return key  # outside anchor (e.g. Windows cross-drive)
    if rel == ".." or rel.startswith(".." + os.sep) or rel.startswith("../"):
        return key  # escaped anchor — keep absolute
    return rel.replace(os.sep, "/")


def _stat_key_to_absolute(key: str, anchor: Path) -> str:
    """Inverse of :func:`_stat_key_to_relative`.

    Re-anchor a stored relative key against ``anchor``. Already-absolute keys
    (legacy indexes, out-of-anchor entries) pass through unchanged so an index
    written by an older graphify remains readable.
    """
    p = Path(key)
    if p.is_absolute():
        return str(p)
    return str(anchor / p)


def _stat_index_file(root: Path) -> Path:
    _out = Path(_GRAPHIFY_OUT)
    base = _out if _out.is_absolute() else Path(root).resolve() / _out
    return base / "cache" / "stat-index.json"


def _ensure_stat_index(root: Path, cache_root: "Path | None" = None) -> None:
    global _stat_index, _stat_index_root, _stat_index_anchor, _stat_index_dirty
    global _stat_index_atexit_registered, _stat_index_path
    new_root = _resolve_cached(Path(cache_root if cache_root is not None else root))
    if _stat_index_root is not None:
        if _stat_index_root == new_root:
            return
        # A later call in the same process named a DIFFERENT cache root
        # (#3989): the index was bound to the first root ever seen and never
        # re-bound, so every root after the first served (on read) whatever
        # the first root's file happened to contain, and (on write/exit)
        # deposited its own freshly-computed entries into the FIRST root's
        # file instead of its own — silently poisoning one project's
        # stat-index.json with paths from a completely different project.
        # Flush the outgoing root's own pending entries to its own file
        # before switching, then load the new root fresh, so each root's
        # file only ever holds that root's own entries.
        warnings.warn(
            f"stat index switched from cache root {str(_stat_index_root)!r} to "
            f"{str(new_root)!r} within one process; each root's "
            "stat-index.json now only reflects its own files, but library "
            "callers crossing project roots in one process should still use "
            "a fresh process per root to avoid losing the fastpath (#3989).",
            RuntimeWarning,
            stacklevel=3,
        )
        _flush_stat_index()
    # _stat_index_root determines the cache FILE location, so honoring an
    # explicit cache_root keeps detect()'s word-count cache under the requested
    # --out dir instead of polluting the scanned corpus with a stray
    # graphify-out/ (#1747). _stat_index_anchor is the separate KEY anchor:
    # in-memory keys stay absolute, but the on-disk index stores in-anchor keys
    # relative so a moved/cloned corpus still hits (#2199) — same load/save
    # re-anchoring the detect manifest uses.
    _stat_index_root = new_root
    # Spell the anchor like the in-memory keys (_normalize_path): callers pass an
    # os_long_path() root, and on Windows relpath() cannot relate "\\?\C:\..." to
    # "C:\...", so every key stayed absolute and a moved corpus missed (#5035).
    _stat_index_anchor = _normalize_path(Path(root).resolve())
    p = _stat_index_file(_stat_index_root)
    _stat_index_path = p
    _stat_index = {}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if not isinstance(k, str):
                        continue
                    if Path(k).is_absolute():
                        # Legacy/out-of-anchor key: pass through, but never
                        # clobber a re-anchored relative (new-format) entry
                        # that resolved to the same absolute path.
                        _stat_index.setdefault(k, v)
                    else:
                        _stat_index[_stat_key_to_absolute(k, _stat_index_anchor)] = v
        except (json.JSONDecodeError, OSError):
            _stat_index = {}
    _stat_index_dirty = False
    if not _stat_index_atexit_registered:
        atexit.register(_flush_stat_index)
        _stat_index_atexit_registered = True


def _flush_stat_index() -> None:
    global _stat_index_dirty, _stat_index_root
    if not _stat_index_dirty or _stat_index_root is None:
        return
    # Use the path captured when this root was bound (#3989), not a fresh
    # _stat_index_file(_stat_index_root) call: a mid-process root switch runs
    # this to flush the OUTGOING root, by which point a caller following the
    # documented set-_GRAPHIFY_OUT-then-call pattern has already pointed
    # _GRAPHIFY_OUT at the NEW root, and re-deriving here would flush the old
    # root's entries into the new root's file instead of its own.
    p = _stat_index_path if _stat_index_path is not None else _stat_index_file(_stat_index_root)
    # Build the on-disk form (#2199): prune entries whose file is gone (the
    # index otherwise grows without bound), then store in-anchor keys as
    # forward-slash relative paths so the index survives a corpus move/clone.
    # Out-of-anchor keys stay absolute (same rule as the detect manifest); a
    # reader tells the formats apart by absoluteness, so no version marker is
    # needed. In-memory keys are untouched — only the serialization changes.
    on_disk: dict[str, dict] = {}
    for k, v in _stat_index.items():
        try:
            if not os.path.exists(k):
                continue
        except OSError:
            continue
        dk = _stat_key_to_relative(k, _stat_index_anchor) if _stat_index_anchor is not None else k
        on_disk[dk] = v
    # Never resurrect a corpus that was deleted while graphify was running
    # (#2974): a hook-launched `graphify update . &` in a short-lived worktree
    # outlives `git worktree remove`, and an unconditional `mkdir -p` here
    # rebuilt the dead path as a husk holding nothing but this index. The
    # index is a pure optimisation, so when its root is gone it is simply not
    # written. Creating graphify-out/cache/ under a root that still exists is
    # unchanged (a first run writes the index before anything else does).
    try:
        if not _stat_index_root.is_dir():
            _stat_index_dirty = False
            return
    except OSError:
        _stat_index_dirty = False
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix="stat-index.", suffix=".tmp")
        try:
            os.write(fd, json.dumps(on_disk, separators=(",", ":")).encode())
            os.close(fd)
            _os_replace_with_fallback(tmp, p)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        pass
    _stat_index_dirty = False


# str(path) -> resolved, normalized key (the stat index's identity for a file).
# detect() asks for it once per scanned file and each answer is a
# `Path.resolve()` syscall pair on Windows; the memo is cleared at the start of
# every scan so a symlink repoint is still seen.
_RESOLVED_KEY_MEMO: dict[str, str] = {}


def clear_resolved_key_memo() -> None:
    _RESOLVED_KEY_MEMO.clear()


def _resolved_key(path: Path) -> str:
    raw = str(path)
    got = _RESOLVED_KEY_MEMO.get(raw)
    if got is None:
        got = str(_normalize_path(_resolve_cached(path)))
        _RESOLVED_KEY_MEMO[raw] = got
    return got


def _normalize_path(path: Path) -> Path:
    """Normalize a path for cache identity without folding case.

    Windows spellings can differ in separators and in the optional
    extended-length prefix. Case is not equivalent on every volume a Windows
    process can reach, so the key keeps the caller's case. Use
    paths.os_long_path() for the path handed to the filesystem.
    """
    import sys
    if sys.platform != "win32":
        return path
    s = str(path)
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]  # \\?\UNC\server\share -> \\server\share
    elif s.startswith("\\\\?\\"):
        s = s[4:]  # strip extended-length prefix \\?\
    return Path(os.path.normpath(s))


def _file_salt(
    raw_path: Path, raw_root: Path, resolved: Path, resolved_root: Path
) -> str:
    """The path component that enters :func:`file_hash`'s digest.

    Split out of ``file_hash`` so :func:`cached_word_count_and_hash` can prime
    the stat index with the exact digest a later ``file_hash`` call would
    compute: both must agree on the salt or the primed entry is never served.
    Keep the two call sites sharing this one implementation.
    """
    try:
        resolved_rel = resolved.relative_to(resolved_root)
    except ValueError:
        # Preserve the existing fallback for a target outside the corpus. An
        # in-root symlink to such a target is excluded by collect_files(), but
        # direct cache callers still rely on the resolved external identity.
        return resolved.as_posix()
    walked = Path(os.path.abspath(raw_path))
    walked_root = Path(os.path.abspath(raw_root))
    try:
        walked_rel = walked.relative_to(walked_root)
    except ValueError:
        # extract() resolves its operational root, while paths collected
        # through a symlinked scan root retain that walked spelling. Find
        # the lexical ancestor representing the resolved corpus root so a
        # leaf symlink still contributes its own relative path to the key.
        walked_rel = None
        for parent in walked.parents:
            try:
                if _normalize_path(parent.resolve()) == resolved_root:
                    walked_rel = walked.relative_to(parent)
                    break
            except OSError:
                continue
        if walked_rel is None:
            walked_rel = resolved_rel
    return walked_rel.as_posix()


def _content_digest(raw: bytes, salt: str, suffix: str) -> str:
    """SHA256 of ``raw`` (frontmatter-stripped for Markdown) plus the salt."""
    content = _body_content(raw) if suffix == ".md" else raw
    return _salted_hexdigest(hashlib.sha256(content), salt)


def _salted_hexdigest(digest, salt: str) -> str:
    digest.update(b"\x00")
    digest.update(salt.encode())
    return digest.hexdigest()


_PREREAD_MAX_BYTES = 1024 * 1024


def file_hash(
    path: Path, root: Path = Path("."), cache_root: "Path | None" = None,
    *, include_frontmatter: bool = False,
) -> str:
    """SHA256 of file contents + path relative to root.

    Uses a stat-based fastpath (size + mtime_ns) to skip full reads when the
    file hasn't changed. Falls through to full SHA256 on first encounter, when
    stat changes, and when the recorded signature is not yet provably stable
    (see :func:`_stat_sig_fresh`) — so two different contents can never share a
    digest. Index is flushed atomically at process exit.

    Using the walked path relative to root keeps distinct symlink aliases from
    sharing an extraction entry while preserving portability across machines
    and checkout directories. Falls back to the resolved path when the walked
    path cannot be expressed relative to root.

    Markdown hashes omit YAML frontmatter by default for semantic cache
    compatibility. AST callers include it because it affects page facts.

    The path handed to the filesystem comes from os_long_path(); the cache key
    preserves case because case sensitivity belongs to the volume, not the
    platform (#4925).
    """
    global _stat_index_dirty
    raw_path = Path(path)
    raw_root = Path(root)
    src = Path(_os_long_path(raw_path))
    root_src = Path(_os_long_path(raw_root))
    # The build's earlier word-count read already computed this exact digest and
    # parked it here keyed by the same (path, root): serving it skips the two
    # Path.resolve() calls below, which dominate a cold load_cached() pass once
    # the content read is gone. Same stat + racily-clean proof as the stat index.
    # The memo holds the plain-slot digest (Markdown frontmatter stripped), so an
    # AST caller asking for a Markdown hash with its frontmatter skips it.
    memo = (
        None
        if include_frontmatter and raw_path.suffix.lower() == ".md"
        else _RUN_HASH.get((str(raw_path), _root_key(raw_root)))
    )
    if memo is not None:
        size, mtime_ns, indexed_at_ns, digest = memo
        try:
            st_memo: "os.stat_result | None" = os.stat(src)
        except OSError:
            st_memo = None
        if (
            st_memo is not None
            and stat.S_ISREG(st_memo.st_mode)
            and st_memo.st_size == size
            and st_memo.st_mtime_ns == mtime_ns
            and mtime_ns + _mtime_granularity_ns() <= indexed_at_ns
        ):
            return digest
    if not src.is_file():
        raise IsADirectoryError(f"file_hash requires a file, got: {src}")

    # The stat index is a cache artifact, so it must follow the cache location
    # (cache_root), not the key-anchor root — otherwise it leaves a stray
    # graphify-out/cache/stat-index.json inside the analyzed source tree even when
    # the AST cache itself is redirected to CWD (#1774 completion).
    #
    # The index root, key and salt use the normalized spelling. The \\?\ form
    # from os_long_path() is for I/O only: as the root it made load_cached()'s
    # plain cache_root look like a second root (#3989), and no key was relative
    # to it, so every key was written absolute (#2199).
    _ensure_stat_index(_normalize_path(raw_root), cache_root=cache_root)
    resolved = _normalize_path(_resolve_cached(src))
    abs_key = str(resolved)
    # The salt is the path component that enters the digest (relative to root, or
    # the absolute-path fallback). The stat-index memo MUST be keyed by it too:
    # the same file hashed under two different roots yields two different digests
    # (this happens within one `--out` run), and a memo keyed only by absolute
    # path served whichever was computed first — making file_hash order-dependent
    # and poisoning the persisted stat-index across runs (#1989). Store one digest
    # per salt so alternating roots don't force re-reads.
    resolved_root = _normalize_path(_resolve_cached(root_src))
    salt = _file_salt(raw_path, raw_root, resolved, resolved_root)

    markdown = src.suffix.lower() == ".md"
    # Keep the two Markdown modes separate in the shared stat fastpath.
    hash_slot = f"ast-md\x00{salt}" if markdown and include_frontmatter else salt
    st: "os.stat_result | None" = None
    try:
        st = src.stat()
        if _stat_sig_fresh(_stat_index.get(abs_key), st):
            hashes = _stat_index[abs_key].get("hashes")
            if isinstance(hashes, dict):
                cached = hashes.get(hash_slot)
                if isinstance(cached, str):
                    return cached
            # Legacy single-digest entries ("hash") don't record which salt
            # produced them, so they are never trusted (#1989) — recompute once.
    except OSError:
        pass

    # Captured BEFORE the read so the stamp can never post-date content that
    # changed while we were reading it (see _stat_sig_fresh).
    observed_at_ns = time.time_ns()
    body_only = markdown and not include_frontmatter
    if not body_only and (st is None or st.st_size > _PREREAD_MAX_BYTES):
        with src.open("rb") as stream:
            digest = _salted_hexdigest(hashlib.file_digest(stream, "sha256"), salt)
        # Discard a preread from an earlier hash of this path.
        _stash_preread_bytes(raw_path, None)
    else:
        raw = src.read_bytes()
        # Reuse the buffer for parsing when possible. Semantic Markdown uses
        # the same frontmatter-stripping digest as cached_word_count_and_hash.
        _stash_preread_bytes(raw_path, raw)
        digest = _content_digest(raw, salt, ".md" if body_only else "")

    if st is not None:
        entry = _stat_entry_for(abs_key, st, observed_at_ns)
        hashes = entry.get("hashes")
        if not isinstance(hashes, dict):
            hashes = {}
            entry["hashes"] = hashes
        hashes[hash_slot] = digest       # preserve a co-located word_count / other salts
        entry.pop("hash", None)     # retire the un-salted legacy digest
        _stat_index_dirty = True

    return digest


def cached_word_count(path: Path, root: Path, compute, cache_root: "Path | None" = None) -> int:
    """Word count with the same (size, mtime_ns) stat-fastpath cache as
    :func:`file_hash`, persisted in the shared stat index.

    ``detect()`` counts words in every PDF/docx/text file to size the corpus,
    which re-opens and re-parses every binary on each run — minutes on a large
    docs corpus even when only a handful of files changed (#1656). This caches
    the count against the file's stat signature so an unchanged file is counted
    once and read from the index thereafter. ``compute(path)`` produces the
    count on a miss. A file that can't be stat'd (e.g. a Windows long path the
    index normalization can't reach) simply recomputes and isn't cached —
    correct, just not accelerated.
    """
    global _stat_index_dirty
    raw_path = Path(path)
    raw_root = Path(root)
    src = Path(_os_long_path(raw_path))
    _ensure_stat_index(_normalize_path(raw_root), cache_root=cache_root)
    abs_key = _resolved_key(src)
    st: "os.stat_result | None" = None
    try:
        st = src.stat()
        entry = _stat_index.get(abs_key)
        if entry is not None and _stat_sig_fresh(entry, st) and "word_count" in entry:
            return entry["word_count"]
    except OSError:
        pass

    # Captured BEFORE compute() reads the file, for the same reason file_hash
    # stamps before its read (see _stat_sig_fresh).
    observed_at_ns = time.time_ns()
    wc = compute(raw_path)

    if st is not None:
        _stat_entry_for(abs_key, st, observed_at_ns)["word_count"] = wc
        _stat_index_dirty = True

    return wc


# MD5 of each file's raw bytes, recorded by the one build-time read that
# detect()'s word count already performs and consumed by save_manifest(), which
# used to open and MD5 every corpus file a second time. The manifest stores MD5
# (not the extraction cache's salted SHA256), so the two cannot be derived from
# each other; deriving both from the same read is the point.
#
# Keyed by the caller's path with the stat signature and the pre-read clock
# reading stored alongside, and served only when the current stat still matches
# AND the file's mtime tick had already closed before that read (the same
# racily-clean rule as _stat_sig_fresh). That makes the lookup a pure function
# of the file's observable state: a long-lived watch/MCP process can never be
# served a hash from a previous rebuild for a changed file. Entries are also
# cleared at the start of each detect() run and consumed (popped) by
# save_manifest(), so memory stays bounded to one build.
_RUN_MD5: dict[str, tuple[int, int, int, str]] = {}

# Same build-scoped idea for the salted cache-key digest detect() primes. The
# stat index already serves it, but reaching that entry in file_hash() costs two
# Path.resolve() calls per file (the file and the root) before the lookup — on
# Windows roughly half of a cold load_cached() pass. Keyed by (caller path,
# resolved root) so a digest hashed under one root is never served under
# another, and validated against the current stat with the same racily-clean
# rule as the stat index.
_RUN_HASH: dict[tuple[str, str], tuple[int, int, int, str]] = {}
_ROOT_KEY_MEMO: dict[str, str] = {}


def _root_key(root: Path) -> str:
    """Resolved identity of a cache-key root, memoized per detect() run."""
    raw = str(root)
    got = _ROOT_KEY_MEMO.get(raw)
    if got is None:
        long_root = Path(_os_long_path(raw))
        try:
            got = str(_normalize_path(long_root.resolve()))
        except OSError:
            got = str(_normalize_path(long_root))
        _ROOT_KEY_MEMO[raw] = got
    return got


def clear_run_md5() -> None:
    """Drop the build-scoped file memos (detect() clears them per scan)."""
    _RUN_MD5.clear()
    _RUN_HASH.clear()
    _ROOT_KEY_MEMO.clear()


def run_file_md5(path: Path, st: "os.stat_result | None" = None) -> "str | None":
    """Return this build's recorded raw-bytes MD5 of ``path``, or None.

    Only served while ``st`` matches the signature recorded at read time and
    the file is provably not racily clean (see module comment above). Pops the
    entry so a single manifest pass consumes it.
    """
    got = _RUN_MD5.pop(str(path), None)
    if got is None:
        return None
    size, mtime_ns, indexed_at_ns, digest = got
    if st is None:
        try:
            st = Path(_os_long_path(path)).stat()
        except OSError:
            return None
    if st.st_size != size or st.st_mtime_ns != mtime_ns:
        return None
    if st.st_mtime_ns + _mtime_granularity_ns() > indexed_at_ns:
        return None
    return digest


def cached_word_count_and_hash(
    path: Path, root: Path, cache_root: "Path | None" = None
) -> int:
    """Word count for a text corpus file, read once per build.

    ``detect()`` counts words in every source file to size the corpus, and a
    cold build then read the same bytes again three more times: once here for
    the count, once in ``load_cached()``'s ``file_hash()`` for the cache key,
    and once in ``save_manifest()`` for the MD5. This is the fused path for
    files whose count is ``count_words()``'s plain-text branch: one
    ``read_bytes()`` produces the count, primes the stat index with the exact
    salted digest ``file_hash()`` would return (so ``load_cached()`` becomes a
    pure stat lookup), and records the MD5 for ``save_manifest()``.

    A warm file whose entry is fresh still returns its cached count without any
    read, exactly like :func:`cached_word_count`; the digest is only primed
    while we are reading anyway. Non-text formats (PDF/docx/xlsx) and binary
    media keep the parser-based :func:`cached_word_count` path.
    """
    global _stat_index_dirty
    raw_path = Path(path)
    raw_root = Path(root)
    src = Path(_os_long_path(raw_path))
    _ensure_stat_index(_normalize_path(raw_root), cache_root=cache_root)
    abs_key = _resolved_key(src)
    st: "os.stat_result | None" = None
    try:
        st = src.stat()
        entry = _stat_index.get(abs_key)
        if entry is not None and _stat_sig_fresh(entry, st) and "word_count" in entry:
            return entry["word_count"]
    except OSError:
        pass

    # Captured BEFORE the read so the stamp can never post-date content that
    # changed while we were reading it (see _stat_sig_fresh).
    observed_at_ns = time.time_ns()
    try:
        raw = src.read_bytes()
    except OSError:
        # count_words() reports 0 for an unreadable file; keep that contract
        # and leave nothing cached (the stat may have been an earlier success).
        return 0

    # Same tokens count_words() produces: text mode with errors="ignore" and
    # str.split() (which treats \n and \r alike, so newline translation is
    # irrelevant), just decoded from the bytes we already have in hand.
    wc = len(raw.decode("utf-8", errors="ignore").split())

    if st is not None:
        resolved_root = _normalize_path(_resolve_cached(Path(_os_long_path(raw_root))))
        resolved = _normalize_path(_resolve_cached(src))
        salt = _file_salt(raw_path, raw_root, resolved, resolved_root)
        entry = _stat_entry_for(abs_key, st, observed_at_ns)
        hashes = entry.get("hashes")
        if not isinstance(hashes, dict):
            hashes = {}
            entry["hashes"] = hashes
        digest = _content_digest(raw, salt, src.suffix.lower())
        hashes[salt] = digest
        entry.pop("hash", None)  # retire any un-salted legacy digest
        entry["word_count"] = wc
        _RUN_HASH[(str(raw_path), _root_key(raw_root))] = (
            st.st_size,
            st.st_mtime_ns,
            observed_at_ns,
            digest,
        )
        _RUN_MD5[str(raw_path)] = (
            st.st_size,
            st.st_mtime_ns,
            observed_at_ns,
            hashlib.md5(raw, usedforsecurity=False).hexdigest(),
        )
        _stat_index_dirty = True

    return wc


def _relativize_source_files_in(payload: dict, root: Path) -> None:
    """Mutate ``payload`` to rewrite absolute ``source_file`` fields as
    forward-slash relative paths from ``root``.

    Mirror of :func:`graphify.watch._relativize_source_files` so cached
    extraction fragments persist in portable form (#777). Out-of-root paths
    pass through unchanged.

    A CWD-relative field is re-anchored too. Extractors stamp ``source_file``
    with the path string ``extract()`` was handed, so relative inputs yield a
    CWD-relative stamp — but the stored format is root-relative, and
    :func:`_absolutize_source_files_in` reads it back as such. When CWD is not
    the inferred root the two disagree and a warm hit resurrects a path that
    names no file (``<root>/src/pages/index.astro`` for an input of
    ``src/pages/index.astro`` under root ``<root>``). Every source_file-GATED
    remap in ``extract()`` then misses — the file-stem prefix pass looks up
    ``Path(source_file).resolve()`` in ``prefix_remap`` — so a warm hit keeps
    the raw-path symbol ids a cold run canonicalizes: symbols stop sharing
    their file node's stem, and for absolute inputs the on-disk path survives
    into the persisted id (#2630). Only rewritten when the CWD-relative
    reading is a real file and the root-relative reading is a different path,
    so a fragment that already stores root-relative (a semantic subagent's,
    see :func:`_normalize_source_file_value`) is left alone.

    Only ``root`` is resolved — ``source_file`` itself is relativized
    symbolically so in-root symlinks keep their original name rather than
    pointing at the resolved target. Same reasoning as
    :func:`graphify.detect._to_relative_for_storage`.
    """
    try:
        root_resolved = Path(root).resolve()
    except OSError:
        return
    # raw_calls (#: Pascal/Delphi cross-file inherited-call resolution) carries
    # source_file the same way nodes/edges/hyperedges do, so it needs the same
    # portable-path treatment for cache entries to round-trip correctly across
    # machines/checkout directories.
    # definition_file (#2990) is a path into the scanned tree exactly like
    # source_file; a cache entry keeping it absolute replayed the build host's
    # layout on every warm hit (#3223).
    relativized = _source_value_relativizer(root_resolved)
    for bucket in ("nodes", "edges", "hyperedges", "raw_calls"):
        for item in payload.get(bucket, []):
            if not isinstance(item, dict):
                continue
            for key in ("source_file", "definition_file"):
                source = item.get(key)
                if not source:
                    continue
                rel = relativized(source)
                if rel is not None:
                    item[key] = rel


def _source_value_relativizer(root_resolved: Path):
    """:func:`_relativized_source_value` memoized for ONE payload traversal.

    Every node, edge and raw_call an extractor produces for a file carries that
    file's own ``source_file`` string, so a single cold-build cache write asked
    for the same answer once per item — 126k ``os.path.relpath`` calls, 8% of
    the per-file extraction CPU, for 849 distinct answers. The memo is local to
    the traversal, so it never outlives the filesystem state
    :func:`_relativized_source_value` probes for a relative value.
    """
    memo: dict[str, "str | None"] = {}

    def relativized(source: str) -> "str | None":
        try:
            return memo[source]
        except KeyError:
            value = memo[source] = _relativized_source_value(source, root_resolved)
            return value

    return relativized


def _relativized_source_value(source: str, root_resolved: Path) -> "str | None":
    """Portable form of one ``source_file``/``definition_file`` value, or
    ``None`` when the value must be left untouched.

    Single source of truth for the per-field rule in
    :func:`_relativize_source_files_in` so the copy-on-write write path
    (:func:`_save_cached_on_disk`) reproduces it byte-for-byte.
    """
    sp = Path(source)
    if not sp.is_absolute():
        # os.path.abspath is lexical (no symlink resolution),
        # matching the symbolic relativization below.
        cwd_form = Path(os.path.abspath(sp))
        try:
            if cwd_form == root_resolved / sp or not cwd_form.exists():
                return None  # already root-relative, or a ghost path
        except OSError:
            return None
        sp = cwd_form
    try:
        rel = os.path.relpath(sp, root_resolved)
    except (ValueError, OSError):
        return None  # out-of-root (e.g. Windows cross-drive)
    if rel == ".." or rel.startswith(".." + os.sep) or rel.startswith("../"):
        return None  # escaped root — keep absolute
    return rel.replace(os.sep, "/")


def _normalize_source_file_value(src: "str | Path", root_resolved: Path) -> str:
    """Return ``src`` in portable form: backslashes flipped to forward slashes,
    then relativized against ``root_resolved`` when the path is in-root.

    Windows ``detect()`` emits absolute backslash paths, and a semantic
    fragment carrying one verbatim used to be persisted as-is — poisoning later
    ``graphify update`` runs with a machine-specific ``source_file`` (#2197).
    Out-of-root absolute paths pass through (slash-normalized only), same
    in/out rule and ``..``-rejection as :func:`_relativize_source_files_in`.
    """
    s = str(src).replace("\\", "/")
    p = Path(s)
    if not p.is_absolute():
        return s
    try:
        rel = os.path.relpath(p, root_resolved)
    except (ValueError, OSError):
        return s  # out-of-root (e.g. Windows cross-drive)
    if rel == ".." or rel.startswith(".." + os.sep) or rel.startswith("../"):
        return s  # escaped root — keep absolute
    return rel.replace(os.sep, "/")


def _semantic_entry_matches_path(result: dict, path: Path, root: Path) -> bool:
    """Whether cached semantic groups belong to the requested walked path.

    Before walked paths entered the cache salt, a symlink could overwrite its
    target's unversioned semantic entry. Rejecting that mismatched legacy
    payload makes the next extraction self-heal instead of replaying it forever.
    """
    expected = _normalize_path(Path(os.path.abspath(path)))
    for bucket in ("nodes", "edges", "hyperedges"):
        for item in result.get(bucket, []):
            if not isinstance(item, dict):
                continue
            source = item.get("source_file")
            if not source:
                continue
            source_path = Path(source)
            if not source_path.is_absolute():
                source_path = Path(root) / source_path
            if _normalize_path(Path(os.path.abspath(source_path))) != expected:
                return False
    return True


# Storage marker standing in for the absolute root a cached id/path was minted
# under (#2257). Extractors mint node ids from the path STRING they are handed
# (``_make_id(str(path))``, ``_file_node_id(path)``), so a cache entry written
# under root A embeds A's slug in every id and edge endpoint. Those are only
# rewritten to the canonical root-relative form by extract()'s whole-graph
# id-remap, which keys its rewrites off the CURRENT run's paths — so on a warm
# hit under root B (a clone, a moved checkout, a second mount) the stored ids
# match no key and A's machine slug survives into graph.json. Entries are
# therefore stored root-anchored: the root's contribution is replaced by this
# marker on write and re-anchored to the current root on read, so a replay is
# portable by construction and reproduces exactly what a cold run under the
# current root would have minted (the pre-remap form every downstream pass in
# extract() expects). Same store-portable/re-anchor-on-load contract as
# ``source_file`` (#777) and the stat index (#2199). Neither ``$`` nor ``-`` can
# occur in a normalized id (``normalize_id`` drops every non-word character), and
# no plausible source literal — a shell ``$root``, a template ``${root}`` — opens
# with this exact token, so the marker cannot collide with extractor output.
_ROOT_MARKER = "$graphify-root$"


def _id_anchor(path_str: str, rel_str: str) -> str:
    """Return the id-slug prefix ``path_str`` contributes above ``rel_str``.

    ``_make_id`` normalizes a whole path string, and normalization distributes
    over path joins (every separator run collapses to one ``_``), so an id
    minted from an absolute path decomposes exactly as
    ``normalize_id(root) + "_" + normalize_id(rel)``. Recovering the root half
    from the file's own two spellings — rather than assuming it equals the
    scan root — keeps the decomposition exact when the extractor was handed an
    unresolved or relative path (a symlinked root such as macOS ``/tmp`` ->
    ``/private/tmp``, or inputs given relative to CWD).

    Returns "" when ``path_str`` contributes no prefix (it already IS the
    relative form) or when the two spellings disagree about the tail — both
    mean "nothing to re-anchor", which leaves the entry untouched.
    """
    from graphify.ids import normalize_id  # ids imports only re/unicodedata: no cycle

    full = normalize_id(path_str)
    tail = normalize_id(rel_str)
    if not tail or full == tail:
        return ""
    suffix = "_" + tail
    return full[: -len(suffix)] if full.endswith(suffix) else ""


def _portability_anchors(path: "str | Path", root: "str | Path") -> tuple[list[str], str, list[str], str]:
    """Root forms to strip from / restore into one cache entry (#2257).

    Returns ``(id_anchors, id_restore, path_anchors, path_restore)``. The two
    ``*_anchors`` lists are the forms a stored value may have been minted from,
    longest first so a shorter form can't shadow a longer one; the two
    ``*_restore`` values are what the CURRENT run's extractor would mint.

    Several spellings are collected because one entry can hold ids minted from
    different forms: this file's own path as passed and as resolved, plus
    cross-file edge targets minted from ANOTHER in-root file's absolute path
    (which share the scan root's spelling). They collapse to a single marker on
    write; that is safe because extract()'s remap registers both the input-form
    and absolute-resolved-form ids for every path (#1529) and maps them to the
    same canonical id, so restoring either one canonicalizes identically.
    """
    from graphify.ids import normalize_id

    try:
        root_resolved = Path(root).resolve()
    except OSError:
        return [], "", [], ""
    try:
        path_resolved = Path(path).resolve()
    except (OSError, RuntimeError):
        path_resolved = Path(path)
    try:
        rel = os.path.relpath(path_resolved, root_resolved)
    except (ValueError, OSError):
        rel = ""

    # Ordered by preference for the restore form: the spelling the extractor was
    # actually handed first, then its resolved form, then the scan root.
    from_given = _id_anchor(str(path), rel)
    from_resolved = _id_anchor(str(path_resolved), rel)
    id_restore = next(
        (a for a in (from_given, from_resolved, normalize_id(str(root_resolved))) if a), ""
    )
    # Every strippable form must be one this same call would RESTORE, or an id
    # is re-anchored under a prefix it was never minted with. That rules out a
    # relative ``root`` spelling ("src"): with an absolute ``path`` the restore
    # form is the resolved slug, so admitting ``src`` as an anchor would rewrite
    # an already-canonical ``src_utils_foo`` into ``<abs-root-slug>_utils_foo``.
    # The two path-derived forms are always safe — they ARE the restore
    # candidates — and cover a relative root on their own whenever the extractor
    # was handed a matching relative path.
    root_id_forms = (normalize_id(str(root_resolved)),)
    if Path(root).is_absolute():
        root_id_forms += (normalize_id(str(root)),)
    id_anchors = sorted(
        {a for a in (from_given, from_resolved, *root_id_forms) if a},
        key=len, reverse=True,
    )
    # Only absolute roots may anchor a PATH value: a relative one ("corpus")
    # would also match a genuinely relative value that merely starts with the
    # same segment, and there is no way to tell the two apart on read.
    path_anchors = sorted(
        {s for s in (str(root_resolved), str(root)) if Path(s).is_absolute()},
        key=len, reverse=True,
    )
    return id_anchors, id_restore, path_anchors, str(root_resolved)


def _rewrite_id_keyed_table_keys(payload: object, fn) -> None:
    """Apply ``fn`` to objc_field_types["tables"] KEYS (#3150).

    That table is the one extractor bucket keyed BY node id, which
    :func:`_rewrite_strings` deliberately never touches - so a cached ObjC
    shard replayed under another root kept absolute-derived class ids as keys
    while the node ids themselves were re-anchored, and the receiver-typing
    pass missed every class.
    """
    ft = payload.get("objc_field_types") if isinstance(payload, dict) else None
    tables = ft.get("tables") if isinstance(ft, dict) else None
    if isinstance(tables, dict):
        ft["tables"] = {
            (fn(k) if isinstance(k, str) else k): v for k, v in tables.items()
        }


def _rewrite_strings(obj: object, fn) -> None:
    """Apply ``fn`` to every string VALUE reachable in ``obj``, in place.

    Values only, never dict keys: rewriting keys blindly could silently
    collide two entries into one. The single id-keyed bucket -
    ``objc_field_types["tables"]`` - is handled by
    :func:`_rewrite_id_keyed_table_keys` beside each call to this (#3150).
    """
    # Iterative walk (explicit stack) rather than recursion: a cached AST payload
    # nests nodes/edges/rationale a few levels deep across tens of thousands of
    # entries, and one suspended frame per container plus a defensive list() copy
    # of every level made this a measurable slice of every warm cache load. Same
    # contract — fn hits string VALUES only, never dict keys; mutating a value in
    # place during iteration is safe (the mapping/list size never changes). Same
    # rewrite as the recursive form (fn is applied to each string independently,
    # so visit order is irrelevant).
    stack: list = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for key, value in cur.items():
                if isinstance(value, str):
                    new = fn(value)
                    if new != value:
                        cur[key] = new
                elif isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(cur, list):
            for i, value in enumerate(cur):
                if isinstance(value, str):
                    new = fn(value)
                    if new != value:
                        cur[i] = new
                elif isinstance(value, (dict, list)):
                    stack.append(value)


def _relativize_ids_in(payload: dict, path: "str | Path", root: Path) -> None:
    """Replace the absolute root inside every stored id / path with the marker.

    Walks the WHOLE payload rather than a list of known buckets. The id form is
    self-identifying — a long casefolded path slug that nothing but an
    absolute-path-derived id can start with — so this reaches carriers a
    hand-maintained bucket list misses or has yet to grow: ``nodes[].id``,
    ``edges[].source``/``target``, hyperedge member lists under any of their
    aliases, ``raw_calls[].caller_nid``, ``swift_extensions[].nid``, plus the
    path-valued ``edges[].target_file``, ``bash_sources[].source_file`` and
    ``*_type_table.path``, which resolution passes need pointing at the current
    root to reproduce a cold run's edges.

    Call AFTER :func:`_relativize_source_files_in`: that stores ``source_file``
    as a bare relative path (the #777 format), and running this first would
    leave it marker-prefixed instead, churning the on-disk format for nothing.
    """
    id_anchors, _, path_anchors, _ = _portability_anchors(path, root)
    if not id_anchors and not path_anchors:
        return

    anchor = _make_id_anchor_fn(id_anchors, path_anchors)
    _rewrite_strings(payload, anchor)
    _rewrite_id_keyed_table_keys(payload, anchor)


def _make_id_anchor_fn(id_anchors: list, path_anchors: list):
    """Build the id/path -> marker rewriter used by both the in-place
    (:func:`_relativize_ids_in`) and copy-on-write (:func:`_save_cached_on_disk`)
    write paths, so the two stay byte-identical."""

    def anchor(value: str) -> str:
        # Path form first: it requires a separator, which an id never contains.
        for a in path_anchors:
            if value == a:
                return _ROOT_MARKER
            for sep in ("/", "\\"):
                if value.startswith(a + sep):
                    return _ROOT_MARKER + "/" + value[len(a) + 1:].replace("\\", "/")
        for a in id_anchors:
            if value.startswith(a + "_"):
                return _ROOT_MARKER + "_" + value[len(a) + 1:]
        return value

    return anchor


def _absolutize_ids_in(payload: dict, path: "str | Path", root: Path) -> None:
    """Inverse of :func:`_relativize_ids_in` — re-anchor to the current root.

    The restored string is assembled by slicing, never by re-normalizing: the
    stored form (``$graphify-root$_pkg_mod_base``) is a storage encoding, not a valid id,
    and running it back through ``normalize_id`` would drop the marker's ``$``
    and fuse it into the slug. Entries written before #2257 carry no marker and
    pass through untouched — they are swept anyway, since AST entries live under
    a per-version directory (:func:`cache_dir`).
    """
    _, id_restore, _, path_restore = _portability_anchors(path, root)

    def restore(value: str) -> str:
        if not value.startswith(_ROOT_MARKER):
            return value
        rest = value[len(_ROOT_MARKER):]
        if not rest:
            return path_restore
        if rest[0] == "/":
            tail = rest[1:]
            return str(Path(path_restore) / tail) if tail else path_restore
        if rest[0] == "_":
            return (id_restore + rest) if id_restore else rest[1:]
        return value

    _rewrite_strings(payload, restore)
    _rewrite_id_keyed_table_keys(payload, restore)


def _absolutize_source_files_in(payload: dict, root: Path) -> None:
    """Inverse of :func:`_relativize_source_files_in`.

    Re-anchor relative ``source_file`` fields against ``root`` so callers
    that load a cached fragment see the same absolute-path shape that a
    fresh in-process extraction would produce. Legacy cache entries with
    absolute ``source_file`` values pass through unchanged.
    """
    try:
        root_resolved = Path(root).resolve()
    except OSError:
        return
    # Every symbol in a file repeats that file's source_file, so a payload holds
    # a few hundred distinct values across tens of thousands of nodes/edges. Cache
    # the absolutized form per distinct string so the Path build + join runs once
    # per file, not once per symbol (#perf). None caches "leave as-is" — an
    # already-absolute or uncoercible value.
    memo: "dict[str, str | None]" = {}
    for bucket in ("nodes", "edges", "hyperedges", "raw_calls"):
        for item in payload.get(bucket, []):
            if not isinstance(item, dict):
                continue
            # Mirror of the relativize side: definition_file re-anchors too (#3223).
            for key in ("source_file", "definition_file"):
                source = item.get(key)
                if not source:
                    continue
                if isinstance(source, str):
                    if source not in memo:
                        sp = Path(source)
                        if sp.is_absolute():
                            memo[source] = None
                        else:
                            try:
                                memo[source] = str(root_resolved / sp)
                            except (TypeError, OSError):
                                memo[source] = None
                    abs_form = memo[source]
                    if abs_form is not None:
                        item[key] = abs_form
                else:
                    # Non-string (malformed producer): keep the original
                    # best-effort coercion rather than key the memo on it.
                    try:
                        sp = Path(source)
                        if not sp.is_absolute():
                            item[key] = str(root_resolved / sp)
                    except (TypeError, OSError):
                        continue


# Top-level buckets whose items carry a re-anchorable source path (mirrors the
# relativize side, `_relativize_source_files_in`).
_SOURCE_FILE_BUCKETS = frozenset({"nodes", "edges", "hyperedges", "raw_calls"})


def _reanchor_payload_in_place(payload: dict, path: "str | Path", root: Path) -> None:
    """One traversal for both re-anchor passes of a warm cache hit.

    Replaces calling :func:`_absolutize_source_files_in` and then
    :func:`_absolutize_ids_in`. The former touches only ``source_file`` /
    ``definition_file`` inside the four source buckets; the latter restores any
    marker-prefixed id or path anywhere in the payload plus the one id-keyed ObjC
    table. The two are disjoint — a bare relative source path never carries the
    marker, and a marker value is never a source_file — so applying both in one
    walk yields the same payload, and the walk itself (two full traversals of
    nodes/edges per hit) was a large part of a warm hit's cost.
    """
    try:
        root_resolved = Path(root).resolve()
    except OSError:
        root_resolved = None
    _, id_restore, _, path_restore = _portability_anchors(path, root)
    marker = _ROOT_MARKER
    abs_cache: dict[str, "str | None"] = {}

    def _absolutized(source: str) -> "str | None":
        sp = Path(source)
        if sp.is_absolute():
            return None  # legacy absolute entry — leave unchanged
        if root_resolved is None:
            return None
        try:
            return str(root_resolved / sp)
        except (TypeError, OSError):
            return None

    def _restore(value: str) -> str:
        if not value.startswith(marker):
            return value
        rest = value[len(marker):]
        if not rest:
            return path_restore
        if rest[0] == "/":
            tail = rest[1:]
            return str(Path(path_restore) / tail) if tail else path_restore
        if rest[0] == "_":
            return (id_restore + rest) if id_restore else rest[1:]
        return value

    stack: list[tuple[object, str, bool]] = [(payload, "", False)]
    while stack:
        cur, bucket, item_level = stack.pop()
        if isinstance(cur, dict):
            for key, value in cur.items():
                if isinstance(value, str):
                    if item_level and key in ("source_file", "definition_file"):
                        if not value:
                            # Mirrors the original pass: an empty source_file is
                            # left alone (and carries no marker to restore).
                            continue
                        cached = abs_cache.get(value, "")
                        if cached == "":
                            cached = _absolutized(value)
                            abs_cache[value] = cached
                        if cached is not None:
                            cur[key] = cached
                        continue
                    new = _restore(value)
                    if new != value:
                        cur[key] = new
                elif isinstance(value, (dict, list)):
                    # The payload's own keys name the bucket; anything deeper keeps
                    # it, so a list under "nodes" stays a nodes bucket.
                    stack.append((value, key if not bucket else bucket, False))
        elif isinstance(cur, list):
            # Only the direct dict items of a source bucket get the source_file
            # transform — the original pass never looked inside an item.
            items_of_source_bucket = bucket in _SOURCE_FILE_BUCKETS
            for i, value in enumerate(cur):
                if isinstance(value, str):
                    new = _restore(value)
                    if new != value:
                        cur[i] = new
                elif isinstance(value, dict):
                    stack.append((value, bucket, items_of_source_bucket))
                elif isinstance(value, list):
                    stack.append((value, bucket, False))
    # The one id-keyed bucket (`objc_field_types["tables"]`) re-anchors its keys
    # too (#3150); `_rewrite_strings` deliberately never touches keys.
    ft = payload.get("objc_field_types") if isinstance(payload, dict) else None
    tables = ft.get("tables") if isinstance(ft, dict) else None
    if isinstance(tables, dict):
        ft["tables"] = {
            (_restore(k) if isinstance(k, str) else k): v for k, v in tables.items()
        }


def cache_dir(root: Path = Path("."), kind: str = "ast",
              prompt_fp: str | None = None) -> Path:
    """Returns the cache directory for ``kind`` - creates it if needed.

    kind is "ast", "semantic", or a mode-namespaced semantic kind such as
    "semantic-deep" (#1894). Separate subdirectories prevent semantic cache
    entries from overwriting AST cache entries for the same source_file (#582).

    AST entries live in graphify-out/cache/ast/v{version}-s{schema}-g{grammars}/, namespaced
    by graphify version, cache-key schema, and tree-sitter grammar set because they depend on extractor
    code and key semantics, not just file contents. Semantic entries are still
    NOT version-namespaced (re-extraction
    costs LLM calls, #1252): they live in graphify-out/cache/semantic/, with
    deep-mode entries beside them in graphify-out/cache/semantic-deep/.

    ``prompt_fp`` (semantic kinds only) adds a p{fingerprint}/ subdirectory so
    entries are attributed to the extraction prompt that produced them (#1939).
    Omitting it yields the historical flat layout, where entries of unknown
    vintage live.
    """
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    if kind == "ast":
        namespace = f"v{_EXTRACTOR_VERSION}-s{_AST_CACHE_SCHEMA}-g{_grammar_fingerprint()}"
    else:
        namespace = f"p{prompt_fp}" if prompt_fp else ""
    key = (cwd, _GRAPHIFY_OUT, str(root), kind, namespace)
    got = _CACHE_DIR_MEMO.get(key)
    if got is not None:
        # A caller may have deleted graphify-out between rebuilds; recreating
        # the directory is a stat on the common path, instead of the
        # Path.resolve() + mkdir this used to do per file.
        if not got.is_dir():
            got.mkdir(parents=True, exist_ok=True)
        return got
    _out = Path(_GRAPHIFY_OUT)
    base = _out if _out.is_absolute() else Path(root).resolve() / _out
    d = base / "cache" / kind
    if namespace:
        d = d / namespace
    if kind == "ast":
        _cleanup_stale_ast_entries(d.parent, d)
    d.mkdir(parents=True, exist_ok=True)
    _CACHE_DIR_MEMO[key] = d
    return d


def _salted_key(h: str, salt: str | None) -> str:
    """Derive the on-disk key from a content hash plus optional salt."""
    if not salt:
        return h
    return hashlib.sha256(f"{h}:{salt}".encode("utf-8")).hexdigest()


def _cache_entry_path(root: Path, kind: str, digest: str, prompt_fp: str | None = None,
                      *, for_write: bool = False) -> Path:
    """Prefer the hash shard within the requested semantic prompt namespace."""
    namespace = cache_dir(root, kind, prompt_fp)
    flat = namespace / f"{digest}.json"
    if kind.startswith("semantic"):
        shard = namespace / digest[:2] / flat.name
        if for_write or os.path.isfile(_os_long_path(shard)):
            return shard
    return flat


def load_cached(path: Path, root: Path = Path("."), kind: str = "ast",
                cache_root: Path | None = None, prompt: "str | Path | None" = None,
                prompt_file: "str | Path | None" = None,
                allow_legacy: bool = True,
                allow_partial: bool = False,
                salt: str | None = None) -> dict | None:
    """Return cached extraction for this file if hash matches, else None.

    Cache key: SHA256 of file contents.
    Semantic entries use {hash[:2]}/{hash}.json inside their namespace.
    Older entries directly inside that namespace are also readable.

    ``root`` anchors the content-hash key and source_file relativization (it
    must stay the inferred common parent so keys remain portable). ``cache_root``
    decouples *where* the cache directory lives from that anchor — the cache is
    an output and must not land inside a read-only/analyzed source tree (#1774).
    When ``cache_root`` is None the location falls back to ``root`` (unchanged
    behavior for existing callers).

    AST entries written by other graphify versions — including the legacy
    flat cache/ layout (pre-0.5.3) and the unversioned cache/ast/ layout —
    are deliberately not consulted: they were produced by a different
    extractor and may be stale.

    ``prompt`` (semantic kinds) is the extraction prompt — text, or a Path to
    the prompt file — that the caller is about to extract with. It selects the
    p{fingerprint}/ namespace, so an entry produced by a different prompt is a
    miss rather than a silent stale hit (#1939). When it is given and the
    fingerprinted namespace misses, ``allow_legacy`` (default True) falls back
    to a flat-layout entry: those predate fingerprinting, so their vintage is
    unknowable — they are served rather than re-billed, and the hit is counted
    so :func:`check_semantic_cache` can report N to the user. Callers that must
    not mix vintages within one entry (see :func:`save_semantic_cache`'s
    ``merge_existing``) pass allow_legacy=False.
    ``salt`` folds extra material into the key for an entry whose validity
    depends on more than the file's bytes — a file the project remaps to
    another language (#2961) parses to a different graph from the same
    content, so it must not hit the entry produced under the old extractor.
    Returns None if no cache entry or file has changed.
    """
    global _legacy_semantic_hits, _corrupt_cache_entries
    location = cache_root if cache_root is not None else root
    try:
        h = file_hash(path, root, cache_root=cache_root, include_frontmatter=kind == "ast")
    except OSError:
        return None
    h = _salted_key(h, salt)
    prompt_fp = _resolve_prompt_fp(prompt, prompt_file)
    # Extended-length form so a deep root does not push the entry past MAX_PATH.
    entry = Path(_os_long_path(_cache_entry_path(location, kind, h, prompt_fp)))
    legacy_hit = False
    if prompt_fp and not entry.exists() and allow_legacy:
        legacy = Path(_os_long_path(_cache_entry_path(location, kind, h)))
        if legacy.exists():
            entry, legacy_hit = legacy, True
    if entry.exists():
        try:
            result = json.loads(entry.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            # Corrupt entry, not a miss: a truncated write or a bad producer
            # (e.g. unescaped Windows backslashes in source_file) leaves JSON
            # that fails to parse on every future run, so the file is silently
            # re-extracted forever. Count it so the run can report it (#2405).
            _corrupt_cache_entries += 1
            return None
        except OSError:
            return None
        # A ``partial`` entry was produced from a truncated LLM response and
        # covers only part of the file's symbols. Serving it as authoritative
        # would return the incomplete node set forever until the file is
        # re-extracted. Treat it as a cache MISS (the normal read path) so the
        # file is re-dispatched and retried. Self-heals: a later complete
        # extraction overwrites the same content-hash key with a non-partial
        # entry. ``allow_partial`` is the one exception — the merge_existing
        # checkpoint peeks at a partial prev so it can accumulate a file's slices
        # across chunks without losing the truncated one (it stays partial).
        if not allow_partial and isinstance(result, dict) and result.get("partial"):
            return None
        # A semantic entry with zero nodes and zero hyperedges is invalid (#2927):
        # an edge-only or empty result (e.g. LLM omitted entities for the file)
        # is not a valid standalone extraction. Treating it as a cache MISS
        # ensures the file is re-dispatched and retried (#933/#1666).
        if (
            not allow_partial
            and kind.startswith("semantic")
            and isinstance(result, dict)
            and not result.get("nodes")
            and not result.get("hyperedges")
        ):
            return None
        if (
            kind.startswith("semantic")
            and isinstance(result, dict)
            and not _semantic_entry_matches_path(result, Path(path), Path(root))
        ):
            return None
        if legacy_hit:
            _legacy_semantic_hits += 1
        # Re-anchor relative source_file fields so callers see the same
        # absolute-path shape that a fresh in-process extraction produces
        # (#777). Legacy entries with absolute source_file pass through.
        if isinstance(result, dict):
            # Both re-anchor passes in one traversal: bare-relative source paths
            # (#777) and marker-prefixed ids/paths minted under the ORIGINAL root
            # (#2257) — without the latter a warm hit under a different absolute
            # root replays ids extract()'s id-remap cannot fix, because they match
            # none of its current-path keys.
            _reanchor_payload_in_place(result, path, root)
            targets = result.pop(_CACHED_TARGETS_KEY, None)
            if isinstance(targets, list) and not all(
                _target_file_present(t, root) for t in targets if isinstance(t, str)
            ):
                return None
        return result
    return None


# Cross-file edges (imports, re-exports, links) carry a ``target_file`` stamp
# naming the file they resolved to. An AST entry is keyed by its own file's
# content only, so a hit replays that resolution after the target is renamed or
# deleted: the edge keeps the id minted from the target's absolute path, which
# extract() maps to a portable id only for targets that exist, so the checkout
# path reached graph.json and a warm build differed from a cold one. The entry
# records the targets that existed when it was written; a hit whose recorded
# target is gone is a miss and the file is extracted again.
_CACHED_TARGETS_KEY = "_cached_target_files"


def _target_file_present(target: str, root: Path) -> bool:
    candidate = Path(target)
    if not candidate.is_absolute():
        candidate = Path(root) / candidate
    try:
        return candidate.is_file()
    except (OSError, ValueError):
        return False


def _present_target_files(result: dict, root: Path) -> list[str]:
    """The ``target_file`` stamps in ``result`` that name an existing file."""
    present: set[str] = set()
    for edge in result.get("edges", []) or []:
        if not isinstance(edge, dict):
            continue
        target = edge.get("target_file")
        if isinstance(target, str) and target and target not in present:
            if _target_file_present(target, root):
                present.add(target)
    return sorted(present)


def _rewrite_strings_cow(obj: object, fn):
    """Copy-on-write counterpart of :func:`_rewrite_strings`.

    Returns ``obj`` itself when ``fn`` changes no reachable string VALUE, and
    otherwise a NEW dict/list that shares every unchanged child by reference and
    holds fresh containers only on the paths where something changed. Same
    value-only traversal rule as :func:`_rewrite_strings` (dict keys and the id-
    keyed ``objc_field_types["tables"]`` bucket are handled separately), so the
    produced value is byte-identical to deep-copying then rewriting in place —
    without ever mutating ``obj``.
    """
    if isinstance(obj, dict):
        new: "dict | None" = None
        for key, value in obj.items():
            if isinstance(value, str):
                nv = fn(value)
                if nv != value:
                    if new is None:
                        new = dict(obj)
                    new[key] = nv
            elif isinstance(value, (dict, list)):
                nv = _rewrite_strings_cow(value, fn)
                if nv is not value:
                    if new is None:
                        new = dict(obj)
                    new[key] = nv
        return new if new is not None else obj
    if isinstance(obj, list):
        new_list: "list | None" = None
        for i, value in enumerate(obj):
            if isinstance(value, str):
                nv = fn(value)
                if nv != value:
                    if new_list is None:
                        new_list = list(obj)
                    new_list[i] = nv
            elif isinstance(value, (dict, list)):
                nv = _rewrite_strings_cow(value, fn)
                if nv is not value:
                    if new_list is None:
                        new_list = list(obj)
                    new_list[i] = nv
        return new_list if new_list is not None else obj
    return obj


def _relativize_source_files_cow(payload: dict, root: Path) -> dict:
    """Copy-on-write counterpart of :func:`_relativize_source_files_in`.

    Returns ``payload`` unchanged (same object) when no ``source_file`` /
    ``definition_file`` field needs rewriting, else a new payload that shallow-
    copies only the affected buckets and their affected item dicts, sharing the
    rest by reference. Never mutates ``payload``.
    """
    try:
        root_resolved = Path(root).resolve()
    except OSError:
        return payload
    relativized = _source_value_relativizer(root_resolved)
    new_payload: "dict | None" = None
    for bucket in ("nodes", "edges", "hyperedges", "raw_calls"):
        items = payload.get(bucket)
        if not items:
            continue
        new_items: "list | None" = None
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            new_item: "dict | None" = None
            for key in ("source_file", "definition_file"):
                source = item.get(key)
                if not source:
                    continue
                rel = relativized(source)
                if rel is not None and rel != source:
                    if new_item is None:
                        new_item = dict(item)
                    new_item[key] = rel
            if new_item is not None:
                if new_items is None:
                    new_items = list(items)
                new_items[i] = new_item
        if new_items is not None:
            if new_payload is None:
                new_payload = dict(payload)
            new_payload[bucket] = new_items
    return new_payload if new_payload is not None else payload


def _relativize_ids_cow(payload: dict, path: "str | Path", root: Path) -> dict:
    """Copy-on-write counterpart of :func:`_relativize_ids_in`.

    Returns ``payload`` unchanged when nothing anchors, else a new payload with
    fresh containers only where ids/paths (and the id-keyed
    ``objc_field_types["tables"]`` keys) were anchored. Never mutates ``payload``.
    """
    id_anchors, _, path_anchors, _ = _portability_anchors(path, root)
    if not id_anchors and not path_anchors:
        return payload
    anchor = _make_id_anchor_fn(id_anchors, path_anchors)
    new = _rewrite_strings_cow(payload, anchor)

    # Mirror _rewrite_id_keyed_table_keys: rewrite objc_field_types["tables"]
    # KEYS, copy-on-write along payload -> objc_field_types -> tables so the
    # caller's objects are never mutated.
    if isinstance(new, dict):
        orig_ft = payload.get("objc_field_types") if isinstance(payload, dict) else None
        ft = new.get("objc_field_types")
        tables = ft.get("tables") if isinstance(ft, dict) else None
        if isinstance(tables, dict):
            rebuilt = {
                (anchor(k) if isinstance(k, str) else k): v for k, v in tables.items()
            }
            # Values are shared by reference, so inequality means a key changed.
            # When equal, the rebuilt dict preserves order and serializes
            # identically, so sharing the original is byte-equivalent.
            if rebuilt != tables:
                if new is payload:
                    new = dict(payload)
                if new.get("objc_field_types") is orig_ft:
                    new["objc_field_types"] = dict(orig_ft)
                new["objc_field_types"]["tables"] = rebuilt
    return new


def _save_cached_on_disk(result: dict, p: Path, root: Path, kind: str) -> dict:
    """Build the portable on-disk payload for :func:`save_cached` WITHOUT
    mutating the caller's ``result``.

    Replaces the former ``copy.deepcopy(result)`` + three in-place rewrites with
    a copy-on-write transform: fresh dicts/lists are allocated only for the
    sub-objects whose fields actually change (``source_file``/``definition_file``
    relativization and root-marker id/path anchoring), and everything else is
    shared by reference. The returned object is byte-identical to the old
    deepcopy path's output. ``result`` is left exactly as the caller passed it.
    """
    work = result
    # target_file presence stamp (#, AST only). Read-only over ``result``; the
    # stamp is added to a fresh top-level dict and is itself anchored by the
    # id/path pass below, exactly as the old deepcopy path did.
    if kind == "ast":
        targets = _present_target_files(result, root)
        if targets:
            work = {**result, _CACHED_TARGETS_KEY: targets}
    # source_file/definition_file -> bare relative (#777). Owns that field's
    # format, so it runs strictly before the id/path anchoring.
    work = _relativize_source_files_cow(work, root)
    # Root -> marker inside ids and remaining paths (#2257).
    work = _relativize_ids_cow(work, p, root)
    return work


def save_cached(path: Path, result: dict, root: Path = Path("."), kind: str = "ast",
                cache_root: Path | None = None, prompt: "str | Path | None" = None,
                prompt_file: "str | Path | None" = None,
                salt: str | None = None) -> None:
    """Save extraction result for this file.

    ``salt`` must match what the corresponding :func:`load_cached` passes
    (see there); it namespaces the key, not the directory.

    Each semantic namespace groups entries by the first two hex digits of the cache key.
    result should be a dict with 'nodes' and 'edges' lists.

    ``root`` anchors the content-hash key and source_file relativization;
    ``cache_root`` (when given) is where the cache directory is written, decoupled
    from ``root`` so the cache never lands inside the analyzed source tree (#1774).

    ``prompt`` (semantic kinds) is the extraction prompt that produced ``result``
    — text, or a Path to the prompt file. It stamps the entry into the
    p{fingerprint}/ namespace so a later run under a different prompt does not
    replay it (#1939). Writes always land in the fingerprinted namespace when a
    prompt is given: an entry of known vintage is never written back into the
    flat unknown-vintage layout.

    No-ops if `path` is not a regular file. Subagent-produced semantic fragments
    occasionally carry a directory path in `source_file`; skipping them prevents
    IsADirectoryError from aborting the whole batch.
    """
    p = Path(path)
    if not p.is_file():
        return
    # Relativize source_file fields against ``root`` before write so the
    # cache file on disk is portable across machines and checkout
    # directories (#777). The cache key is content-hashed so lookup is
    # already path-independent; this fixes the embedded path leak.
    #
    # Serialize a relativized copy rather than mutating the caller's dict —
    # downstream pipeline steps (notably extract.py's AST prefix remap, which
    # looks up Path(source_file).resolve() in a prefix table) depend on the
    # source_file field's original absolute form. Mutating the input here would
    # silently break those remaps on the first extraction pass.
    #
    # This used to ``copy.deepcopy(result)`` and rewrite in place. deepcopy is a
    # heavy per-file cost on every cold-build cache write; :func:`_save_cached_on_disk`
    # instead builds the same portable payload copy-on-write — allocating fresh
    # dicts/lists only for the sub-objects whose fields are actually rewritten and
    # sharing the rest by reference — so ``result`` is still never mutated (the
    # anchoring would otherwise corrupt the caller's absolute source_file/ids) and
    # the on-disk bytes are unchanged.
    on_disk = result
    if isinstance(result, dict):
        on_disk = _save_cached_on_disk(result, p, root, kind)
    h = _salted_key(
        file_hash(p, root, cache_root=cache_root, include_frontmatter=kind == "ast"),
        salt,
    )
    location = cache_root if cache_root is not None else root
    # Extended-length form: under a deep root the entry, and its longer temp
    # name, overrun Windows MAX_PATH and the write fails the whole extraction.
    prompt_fp = _resolve_prompt_fp(prompt, prompt_file)
    entry = _os_long_path(_cache_entry_path(location, kind, h, prompt_fp, for_write=True))
    target_dir = os.path.dirname(entry)
    # Ensure target_dir exists for all cache kinds (not just semantic).
    # Fixes: non-semantic kinds (e.g., "ast") could fail with FileNotFoundError
    # in tempfile.mkstemp if the directory doesn't exist yet.
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=f"{h}.", suffix=".tmp")
    # Track whether fd ownership has been transferred to os.fdopen.
    # Once transferred, fd must not be closed again (EBADF on double-close).
    fd_owned_by_f = False
    try:
        # Wrap the raw fd with os.fdopen to guarantee full writes (handles
        # short writes automatically) and single close on context exit.
        # Fixes: raw os.write() called once without handling short writes,
        # risking silent JSON truncation on large payloads.
        with os.fdopen(fd, "wb") as f:
            fd_owned_by_f = True
            f.write(json.dumps(on_disk).encode())
        # Atomic replace happens AFTER the fd is closed by the context manager.
        # Fixes: os.close(fd) was called before _os_replace_with_fallback(),
        # and except block would call os.close(fd) a second time on failure,
        # causing EBADF double-close (and in multi-threaded extraction,
        # risking closing another thread's newly allocated FD).
        _os_replace_with_fallback(tmp_path, entry)
    except Exception:
        # fd is already closed by the with-block if fd_owned_by_f is True.
        # Only close if ownership was NOT transferred (e.g., fdopen failed).
        if not fd_owned_by_f:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def cached_files(root: Path = Path(".")) -> set[str]:
    """Return set of file hashes that have a valid cache entry (any kind)."""
    base = Path(root).resolve() / _GRAPHIFY_OUT / "cache"
    hashes: set[str] = set()
    # Legacy flat entries
    if base.is_dir():
        hashes.update(p.stem for p in base.glob("*.json"))
    # Namespaced entries, all globbed recursively: ast/ has per-version subdirs,
    # semantic-deep/ holds --mode deep entries (#1894), and both semantic kinds
    # have per-prompt-fingerprint subdirs alongside pre-fingerprint flat entries
    # (#1939).
    for kind in ("ast", "semantic", "semantic-deep"):
        d = base / kind
        if d.is_dir():
            hashes.update(p.stem for p in d.glob("**/*.json"))
    return hashes


def clear_cache(root: Path = Path(".")) -> None:
    """Delete all cache entries (ast/, semantic/, semantic-deep/, and legacy
    flat entries)."""
    base = Path(root).resolve() / _GRAPHIFY_OUT / "cache"
    # Legacy flat entries
    if base.is_dir():
        for f in base.glob("*.json"):
            f.unlink()
    # Namespaced entries, all globbed recursively: ast/ has per-version subdirs,
    # semantic-deep/ holds --mode deep entries (#1894), and both semantic kinds
    # have per-prompt-fingerprint subdirs (#1939).
    for kind in ("ast", "semantic", "semantic-deep"):
        d = base / kind
        if d.is_dir():
            for f in d.glob("**/*.json"):
                f.unlink()


def prune_semantic_cache(root: Path, live_hashes: set[str]) -> int:
    """Remove orphaned semantic cache entries, returning the count pruned.

    The semantic cache is content-hash-keyed (``{file_hash}.json`` under
    ``cache/semantic/``) and deliberately UNVERSIONED — entries are produced by
    the LLM from file contents, so invalidating them on every release would
    re-bill extraction. Because it is unversioned it is also never swept by the
    AST version-cleanup, so every content change or file deletion leaves a
    permanent orphan entry that accumulates unbounded.

    This sweeps ``cache/semantic/**/*.json`` AND ``cache/semantic-deep/**/*.json``
    (the ``--mode deep`` namespace, #1894) and deletes any entry whose stem
    (the content hash) is not in ``live_hashes`` — the hashes of the current
    live document set. Both namespaces are pruned against the SAME live set:
    liveness is content-based and mode-independent, so a hash that is live for
    one namespace is live for both. Skipping the deep namespace would re-grow
    the unbounded-orphan problem this function fixed (#1527). ``*.tmp``
    atomic-write temporaries are skipped, and only these directories are
    touched (never ``cache/ast/**`` or anything else). The unversioned design
    is preserved: we prune by liveness, not by version.

    The sweep recurses into the per-prompt-fingerprint subdirs (#1939) for the
    same reason it covers the deep namespace: a glob that stopped at the top
    level would leave every fingerprinted entry permanently unprunable. Entries
    under a fingerprint other than the current one are pruned by liveness only,
    never swept wholesale the way :func:`_cleanup_stale_ast_entries` sweeps old
    AST versions — two hosts with different prompts (verbose vs compact
    extraction-spec) can share one graphify-out/, and a wholesale sweep would
    have each run delete the other's entries and re-bill extraction on every
    alternation. Liveness keeps the total bounded by live docs × prompts seen.

    Best-effort, mirroring :func:`_cleanup_stale_ast_entries`: each unlink is
    wrapped in ``try/except OSError`` and a failure is ignored. The worst-case
    failure mode is benign — a surviving orphan costs only one re-extraction of
    one doc on a future run, never incorrect output.
    """
    _out = Path(_GRAPHIFY_OUT)
    base = _out if _out.is_absolute() else Path(root).resolve() / _out
    pruned = 0
    for kind in ("semantic", "semantic-deep"):
        semantic_dir = base / "cache" / kind
        if not semantic_dir.is_dir():
            continue
        for entry in semantic_dir.glob("**/*.json"):
            if entry.stem in live_hashes:
                continue
            try:
                entry.unlink()
                pruned += 1
            except OSError:
                pass
    return pruned


def check_semantic_cache(
    files: list[str],
    root: Path = Path("."),
    mode: str | None = None,
    prompt: "str | Path | None" = None,
    prompt_file: "str | Path | None" = None,
    cache_root: "Path | None" = None,
) -> tuple[list[dict], list[dict], list[dict], list[str]]:
    """Check semantic extraction cache for a list of absolute file paths.

    Returns (cached_nodes, cached_edges, cached_hyperedges, uncached_files).
    Uncached files need Claude extraction; cached files are merged directly.

    ``mode`` selects the cache namespace: ``None`` (the default) reads
    ``cache/semantic/`` — byte-identical to the historical behavior, so
    existing callers that omit it (including older installed skill flows)
    are unaffected. A non-None mode (e.g. ``"deep"``) reads
    ``cache/semantic-{mode}/`` instead, so deep-mode results never shadow
    (or get shadowed by) standard-mode entries for the same content (#1894).

    ``prompt`` is the extraction prompt this run will use for the uncached
    files — the prompt text (Python path) or a Path to the prompt file the
    agent loaded (skill path, ``references/extraction-spec.md``). Supplying it
    restricts hits to entries produced by that same prompt, so an upgrade that
    changed the prompt re-extracts instead of replaying the older vintage
    (#1939). Entries written before fingerprinting existed still hit — their
    vintage is unknowable and dropping them would re-bill a whole corpus — but
    a warning reports how many were served. Omitting ``prompt`` keeps the
    historical behavior for existing callers.

    ``cache_root`` decouples *where* the cache is read from the key-anchor
    ``root``, mirroring :func:`load_cached` and :func:`save_semantic_cache`
    (#1774 / #1990). With ``--out``, pass the corpus as ``root`` (so content-hash
    keys and relative-path resolution stay anchored to the source tree) and the
    output directory as ``cache_root``. Omitting it keeps ``root`` for both.
    """
    global _legacy_semantic_hits
    kind = "semantic" if mode is None else f"semantic-{mode}"
    cached_nodes: list[dict] = []
    cached_edges: list[dict] = []
    cached_hyperedges: list[dict] = []
    uncached: list[str] = []
    legacy_before = _legacy_semantic_hits
    corrupt_before = _corrupt_cache_entries

    for fpath in files:
        p = Path(fpath)
        if not p.is_absolute():
            p = Path(root) / p
        result = load_cached(p, root, kind=kind, cache_root=cache_root,
                             prompt=prompt, prompt_file=prompt_file)
        if result is not None:
            cached_nodes.extend(result.get("nodes", []))
            cached_edges.extend(result.get("edges", []))
            cached_hyperedges.extend(result.get("hyperedges", []))
        else:
            uncached.append(fpath)

    legacy = _legacy_semantic_hits - legacy_before
    if legacy:
        warnings.warn(
            f"{legacy} semantic cache entr{'y' if legacy == 1 else 'ies'} predate "
            "extraction-prompt fingerprinting and were written by an unknown prompt "
            "version; they were replayed as-is, so this graph may mix extraction "
            "vintages. Re-run with --force (or GRAPHIFY_FORCE=1) to re-extract them "
            "with the current prompt (#1939).",
            RuntimeWarning,
            stacklevel=2,
        )

    corrupt = _corrupt_cache_entries - corrupt_before
    if corrupt:
        warnings.warn(
            f"{corrupt} semantic cache entr{'y' if corrupt == 1 else 'ies'} could "
            "not be parsed as JSON and were treated as misses, so those files were "
            "re-extracted. A corrupt entry stays on disk and fails again every run; "
            "run with --force (or GRAPHIFY_FORCE=1) to rewrite them, or clear the "
            "cache to stop paying for the re-extraction (#2405).",
            RuntimeWarning,
            stacklevel=2,
        )

    return cached_nodes, cached_edges, cached_hyperedges, uncached


def _group_has_partial_marker(group: dict) -> bool:
    """True if any node/edge/hyperedge in a per-file group carries the internal
    ``_partial`` truncation marker set by the adaptive-retry give-up sites.

    The marker rides the item dicts up through every chunk merge, so it reaches
    ``save_semantic_cache`` on BOTH the incremental checkpoint path (llm.py) and
    the final authoritative save (cli.py) without either caller having to thread
    an extra argument — the final save would otherwise overwrite a checkpoint's
    ``partial`` flag with a clean-looking entry.
    """
    for bucket in ("nodes", "edges", "hyperedges"):
        for item in group.get(bucket, []):
            if isinstance(item, dict) and item.get("_partial"):
                return True
    return False


def _semantic_source_matcher(
    root: Path,
) -> tuple[Callable[[str | Path], Path], Callable[[str | Path], str]]:
    """Shared path-identity machinery for the semantic-scope guards (#1757/#2926).

    ``save_semantic_cache``'s write allowlist and ``scope_semantic_result``'s
    graph-feed filter must agree on exactly which ``source_file`` values are in
    scope, so both derive their matching from this one implementation rather
    than parallel copies that could drift apart.

    Returns ``(source_identity, normalize_value)`` closed over ``root``:

    - ``normalize_value(src)`` maps a raw ``source_file`` to its portable
      relative forward-slash form (#2197),
    - ``source_identity(value)`` maps any form (relative or absolute, against
      the walked or the resolved root) to the single canonical walked path
      that identities are compared against.
    """
    root_walked = _normalize_path(Path(os.path.abspath(root)))
    root_resolved = _normalize_path(Path(root).resolve())

    def normalize_value(src: str | Path) -> str:
        norm = _normalize_source_file_value(src, root_walked)
        if Path(norm).is_absolute() and root_walked != root_resolved:
            norm = _normalize_source_file_value(src, root_resolved)
        return norm

    def source_identity(value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = root_walked / path
        elif root_walked != root_resolved:
            normalized = _normalize_path(Path(os.path.abspath(path)))
            try:
                relative = normalized.relative_to(root_resolved)
            except ValueError:
                pass
            else:
                path = root_walked / relative
        return _normalize_path(Path(os.path.abspath(path)))

    return source_identity, normalize_value


def save_semantic_cache(
    nodes: list[dict],
    edges: list[dict],
    hyperedges: list[dict] | None = None,
    root: Path = Path("."),
    merge_existing: bool = False,
    allowed_source_files: Iterable[str | Path] | None = None,
    mode: str | None = None,
    prompt: "str | Path | None" = None,
    prompt_file: "str | Path | None" = None,
    partial_source_files: Iterable[str | Path] | None = None,
    cache_root: "Path | None" = None,
) -> int:
    """Save semantic extraction results to cache, keyed by source_file.

    Groups nodes and edges by source_file, then saves one cache entry per file
    under cache/semantic/ (separate from AST entries in cache/ast/) to prevent
    hash-key collisions (#582).

    ``mode`` selects the cache namespace, mirroring
    :func:`check_semantic_cache`: ``None`` (the default) writes
    ``cache/semantic/`` — byte-identical to the historical behavior for
    existing callers that omit it — while a non-None mode (e.g. ``"deep"``)
    writes ``cache/semantic-{mode}/`` so richer deep-mode results never
    overwrite standard-mode entries and vice versa (#1894).

    When ``merge_existing`` is True, any already-cached entry for a file is
    unioned with the new results before saving instead of being overwritten.
    This lets callers checkpoint incrementally (e.g. once per chunk) without
    dropping a prior slice of a large file that was split across chunks.

    When ``allowed_source_files`` is provided, only those files may be used as
    cache-write keys. Semantic nodes can legitimately mention another corpus
    file, but a model must not be able to replace that file's complete cache
    entry unless the file was part of the current extraction batch (#1757).

    When ``partial_source_files`` is provided, entries for those files are
    stamped ``partial: True`` — the extraction was truncated, so the entry is
    incomplete and :func:`load_cached` must treat it as a miss. Partial-ness is
    ALSO detected intrinsically from a ``_partial`` marker on any grouped item,
    so the flag survives even when a caller (e.g. cli.py's final save) does not
    pass ``partial_source_files``.

    ``prompt`` is the extraction prompt that produced these results — text, or
    a Path to the prompt file. It stamps entries into the p{fingerprint}/
    namespace so a later run under a different prompt re-extracts rather than
    replaying them (#1939). Pass the same prompt here as to
    :func:`check_semantic_cache`, or the write lands in a namespace the next
    read won't consult.

    ``cache_root`` decouples *where* the cache directory is written from the
    source-key anchor ``root`` — mirroring the same split that :func:`load_cached`
    and :func:`save_cached` already expose (#1774). When given, cache files land
    under ``cache_root`` while ``source_file`` paths are still resolved and
    relativized against ``root``. When omitted, ``root`` is used for both
    purposes (unchanged behaviour for existing callers). This fixes checkpoints
    and the final save going to the corpus tree instead of ``--out`` (#1990,
    #1991).

    Returns the number of files cached.
    """
    from collections import defaultdict

    kind = "semantic" if mode is None else f"semantic-{mode}"
    source_path, _normalize_value = _semantic_source_matcher(root)

    def _normalized(item: dict) -> dict:
        """Copy of ``item`` with a portable ``source_file`` (#2197).

        Normalizing BEFORE grouping means both the group key and the persisted
        item carry the relative forward-slash form, so a fragment whose
        source_file arrived absolute (Windows detect() output) can never be
        cached verbatim. A shallow copy keeps the caller's dicts untouched —
        downstream steps may still rely on the original absolute shape (same
        reasoning as :func:`save_cached`'s on-disk copy-on-write transform).
        """
        src = item.get("source_file")
        if not src:
            return item
        norm = _normalize_value(src)
        if norm != src:
            item = {**item, "source_file": norm}
        return item

    by_file: dict[str, dict] = defaultdict(lambda: {"nodes": [], "edges": [], "hyperedges": []})
    owner_by_id: dict[str, str | None] = {}
    infer_edge_owner = any(not edge.get("source_file") for edge in edges)
    for n in nodes:
        n = _normalized(n)
        src = n.get("source_file", "")
        if src:
            by_file[src]["nodes"].append(n)
        if infer_edge_owner and isinstance(nid := n.get("id"), str) and nid:
            owner = src or None
            if owner_by_id.setdefault(nid, owner) != owner:
                owner_by_id[nid] = None  # Conflicting node provenance is ambiguous.
    for e in edges:
        e = _normalized(e)
        src = e.get("source_file", "")
        if not src:
            left, right = e.get("source"), e.get("target")
            if isinstance(left, str) and isinstance(right, str):
                owner = owner_by_id.get(left)
                if owner and owner == owner_by_id.get(right):
                    # The normal file allowlist and endpoint checks still apply.
                    e = {**e, "source_file": owner}
                    src = owner
        if src:
            by_file[src]["edges"].append(e)
    for h in (hyperedges or []):
        h = _normalized(h)
        src = h.get("source_file", "")
        if src:
            by_file[src]["hyperedges"].append(h)

    def resolved_source_path(value: str | Path) -> Path:
        path = source_path(value)
        try:
            return path.resolve()
        except (OSError, RuntimeError):
            # Keep the cache write best-effort for inaccessible paths or a
            # symlink loop emitted by an untrusted semantic result.
            return Path(os.path.abspath(path))

    allowed_paths = None
    if allowed_source_files is not None:
        allowed_paths = {source_path(path) for path in allowed_source_files}

    def _recover_group_path(fpath: str) -> tuple[Path, Path]:
        """Return ``(cache_path, resolved_path)`` for one ``by_file`` group,
        recovering an unresolvable ``source_file`` via an unambiguous
        basename match against ``allowed_paths`` when one is available (#2973).

        The adaptive-retry split path (``llm.py``'s bisect-and-retry on a
        chunk that overflowed a weak/local backend's context) sometimes
        re-prompts with a reduced file subset and loses track of which of
        the original chunk's files a given node came from, so its
        ``source_file`` never resolves to a real path at all. Recovering it
        against the known-good, already-dispatched allowlist -- and ONLY
        when the basename is unambiguous there -- lets that group's nodes
        and edges reach the cache instead of silently vanishing on every
        incremental run. A genuinely bogus or ambiguous basename still
        falls through unrecovered to the existing skip behavior below.
        """
        cache_path = source_path(fpath)
        resolved = resolved_source_path(fpath)
        if not resolved.is_file() and allowed_paths is not None:
            candidates = [ap for ap in allowed_paths if ap.name == cache_path.name]
            if len(candidates) == 1:
                cache_path = candidates[0]
                resolved = candidates[0]
        return cache_path, resolved

    partial_paths = None
    if partial_source_files is not None:
        partial_paths = {source_path(path) for path in partial_source_files}
        # A chunk that truncated to an EMPTY parse contributes no grouped items,
        # so its file is absent from by_file and the write loop below would never
        # stamp it partial — leaving a prior clean slice looking complete (#1950
        # empty-parse gap). Seed an empty group for each named partial file that
        # isn't already present, so the loop merges its existing entry and stamps
        # it partial. Keyed by walked path (deduped against present groups).
        _present = {source_path(k) for k in by_file}
        for _pp in partial_paths:
            if _pp not in _present:
                by_file[str(_pp)]  # defaultdict: create an empty {nodes,edges,hyperedges}

    def group_skipped(fpath: str) -> bool:
        """Mirror the write-loop skip condition for one source_file group."""
        cache_path, p = _recover_group_path(fpath)
        return not p.is_file() or (
            allowed_paths is not None and cache_path not in allowed_paths
        )

    # Dangling-reference pruning (#1916). A node group is skipped by the write
    # loop below when its source_file is not a real file (ghost path) or is
    # out-of-scope per the #1757 guard — but an edge/hyperedge in an ALLOWED
    # group that references a node id from a skipped group used to be written
    # verbatim, so on replay (check_semantic_cache) it dangled forever (the
    # #1895 merged-result filter runs AFTER this checkpoint write and is
    # bypassed entirely on replay). Compute the node ids that will be skipped
    # and drop any to-be-written edge whose endpoint — or hyperedge whose
    # member (whole-hyperedge drop, mirroring #1895) — references one. Gated
    # on allowed_source_files so unscoped callers stay byte-identical.
    if allowed_paths is not None:
        skipped_ids: set = set()
        written_ids: set = set()
        for fpath, result in by_file.items():
            target = skipped_ids if group_skipped(fpath) else written_ids
            for n in result["nodes"]:
                nid = n.get("id")
                if nid is None:
                    continue
                try:
                    hash(nid)
                except TypeError:
                    continue
                target.add(nid)
        # A duplicate-attribution node (defined in a skipped AND a written
        # group) still reaches the cache — don't over-prune references to it.
        skipped_ids -= written_ids
        if skipped_ids:

            def edge_dangles(e: dict) -> bool:
                try:
                    return e.get("source") in skipped_ids or e.get("target") in skipped_ids
                except TypeError:
                    # Non-hashable endpoint from an untrusted result; leave it
                    # to build-time validation rather than fail the save.
                    return False

            def hyperedge_dangles(h: dict) -> bool:
                try:
                    return bool(skipped_ids & set(h.get("nodes") or []))
                except TypeError:
                    return False

            for fpath, result in by_file.items():
                if group_skipped(fpath):
                    continue
                result["edges"] = [e for e in result["edges"] if not edge_dangles(e)]
                result["hyperedges"] = [
                    h for h in result["hyperedges"] if not hyperedge_dangles(h)
                ]

    saved = 0
    skipped_not_file = 0
    for fpath, result in by_file.items():
        cache_path, p = _recover_group_path(fpath)
        if p.is_file():
            if cache_path != source_path(fpath):
                # #2973: recovery only redirected the WRITE KEY. Each item in
                # this group still carries the original unresolvable
                # source_file string, and _semantic_entry_matches_path
                # rejects an entry on read if any item's source_file doesn't
                # match the path it was loaded under -- so leaving the old
                # value in place would write a "successful" entry that can
                # never actually be read back, silently reproducing the same
                # loss this recovery exists to fix.
                corrected = _normalize_value(str(cache_path))
                result = {
                    **result,
                    "nodes": [{**n, "source_file": corrected} for n in result["nodes"]],
                    "edges": [{**e, "source_file": corrected} for e in result["edges"]],
                    "hyperedges": [
                        {**h, "source_file": corrected} for h in result["hyperedges"]
                    ],
                }
            if allowed_paths is not None and cache_path not in allowed_paths:
                warnings.warn(
                    "semantic cache skipped out-of-scope source_file "
                    f"{fpath!r}; the file was not dispatched for extraction",
                    RuntimeWarning,
                    stacklevel=2,
                )
                continue
            if merge_existing:
                # allow_legacy=False: merging a pre-fingerprint entry into this
                # write would fuse two prompt vintages inside a single entry and
                # then stamp the result as current-vintage — the exact mixing
                # #1939 is about, made unfixable because the entry now claims a
                # prompt that only produced half of it.
                # allow_partial=True: a file split into slices across chunks
                # accumulates here; if an earlier slice truncated, keep its nodes
                # in the union AND let the entry stay partial (the _partial
                # markers ride through, so is_partial below re-detects it) rather
                # than a later clean slice silently replacing it and promoting the
                # half-file to complete.
                prev = load_cached(cache_path, root, kind=kind, cache_root=cache_root,
                                   prompt=prompt, prompt_file=prompt_file,
                                   allow_legacy=False, allow_partial=True)
                _prev_partial = bool(prev.get("partial")) if prev else False
                if prev:
                    result = {
                        "nodes": (prev.get("nodes", []) or []) + result["nodes"],
                        "edges": (prev.get("edges", []) or []) + result["edges"],
                        "hyperedges": (prev.get("hyperedges", []) or []) + result["hyperedges"],
                    }
            else:
                _prev_partial = False
            # A file is partial if the caller named it, any of its grouped items
            # carries the intrinsic ``_partial`` marker, OR the entry it merged
            # onto was already partial (an empty-parse truncation leaves a
            # ``partial: True`` entry with no item markers, so a later clean slice
            # merging over it must NOT silently promote the half-file to complete
            # — #1950). Copy so the caller's dict is never mutated. A genuine
            # complete re-extraction (merge_existing=False) overwrites the
            # content-hash key with a non-partial entry that then serves normally.
            is_partial = (
                (partial_paths is not None and cache_path in partial_paths)
                or _group_has_partial_marker(result)
                or _prev_partial
            )
            if is_partial:
                result = {**result, "partial": True}
            # A semantic extraction with zero nodes and zero hyperedges is not a valid
            # standalone extraction (#2927): edge-only or empty results must not be
            # cached, so that subsequent runs can re-dispatch and retry the file (#933/#1666).
            if not is_partial and not (result.get("nodes") or result.get("hyperedges")):
                continue
            save_cached(cache_path, result, root, kind=kind, cache_root=cache_root,
                        prompt=prompt, prompt_file=prompt_file)
            saved += 1
        else:
            skipped_not_file += 1
    if skipped_not_file and skipped_not_file == len(by_file):
        warnings.warn(
            f"save_semantic_cache: all {skipped_not_file} source_file group(s) were "
            "skipped because their paths do not resolve to real files. This usually "
            "means ``root`` is anchored to the wrong directory (e.g. the --out "
            "directory instead of the corpus root). Pass the corpus directory as "
            "``root`` and the output directory as ``cache_root`` (#1991).",
            RuntimeWarning,
            stacklevel=2,
        )
    return saved


def mark_semantic_cache_partial(
    files: Iterable[str | Path],
    root: Path = Path("."),
    *,
    mode: str | None = None,
    prompt: "str | Path | None" = None,
    prompt_file: "str | Path | None" = None,
    cache_root: "Path | None" = None,
) -> list[Path]:
    """Stamp the serving semantic cache entry for each file ``partial: True``.

    The semantic cache is deliberately unversioned and content-hash keyed, so a
    degraded extraction — e.g. a document chunk that returned only its
    file-level node — is otherwise replayed as authoritative on every later
    run. The #3203 shrink guard keeps refusing the graph write while the cache
    keeps suppressing the LLM call that could heal it, so the corpus is stuck
    until an operator deletes the entry by hand (#5083).

    The guard compares against graph.json, which :func:`save_semantic_cache`
    deliberately does not read (the cache writer does not know the graph), so
    the CLI marks the entry after the fact instead. ``load_cached`` already
    treats ``partial`` as a miss: the next run re-dispatches the file and a
    complete extraction overwrites the same content-hash key with a clean
    entry, which is the self-healing path the ``_partial`` truncation flag
    already uses.

    Marks the entry the read path would actually serve — the
    prompt-fingerprint namespace when it exists, else the pre-fingerprint flat
    layout ``load_cached`` falls back to — so a legacy entry cannot keep
    shadowing the marked one.

    ``files`` may be absolute, or relative to ``root`` (the shape of the shrink
    guard's canonical ``source_file`` keys). Returns the entry paths actually
    marked. Best-effort: a missing, unreadable or already-partial entry is
    skipped rather than failing the extraction.
    """
    kind = "semantic" if mode is None else f"semantic-{mode}"
    location = cache_root if cache_root is not None else root
    prompt_fp = _resolve_prompt_fp(prompt, prompt_file)
    marked: list[Path] = []
    for value in files:
        p = Path(value)
        if not p.is_absolute():
            p = Path(root) / p
        try:
            h = file_hash(p, root, cache_root=cache_root)
        except (OSError, ValueError):
            continue
        candidates: list[Path] = []
        if prompt_fp:
            candidates.append(_cache_entry_path(location, kind, h, prompt_fp))
        candidates.append(_cache_entry_path(location, kind, h))
        entry = next(
            (c for c in candidates if os.path.isfile(_os_long_path(c))), None
        )
        if entry is None:
            continue
        # Extended-length form for I/O only: under a deep root the entry path
        # overruns Windows MAX_PATH. Report the logical path to callers.
        io_entry = Path(_os_long_path(entry))
        try:
            payload = json.loads(io_entry.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("partial"):
            continue
        payload["partial"] = True
        # Match save_cached's I/O: the temp file and the replace dest both use
        # the extended-length form so a deep root cannot fail the write.
        fd, tmp_path = tempfile.mkstemp(
            dir=str(Path(_os_long_path(entry.parent))),
            prefix=f"{entry.stem}.",
            suffix=".tmp",
        )
        try:
            os.write(fd, json.dumps(payload).encode())
            os.close(fd)
            _os_replace_with_fallback(tmp_path, io_entry)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            continue
        marked.append(entry)
    return marked


def drop_unreported_chunk_sources(out_dir: Path, root: Path) -> tuple[list[str], int]:
    """Treat a dispatched file with no coverage entry as unread (skill path, #2225).

    A semantic subagent reports how many lines of each file it read in its chunk's
    ``coverage`` map. A file it never opened can still get nodes guessed from its
    name, and has no entry (or 0), so a check of the reported counts alone passes it
    and the guesses are cached as a complete extraction. This finds every file in
    ``.graphify_uncached.txt`` that is non-empty on disk, is not an image (images
    have no line count) and has no positive count; drops what the chunk files
    attribute to it; and returns those files, verbatim, for the caller to mark
    partial so the next ``--update`` re-dispatches them.

    Items are dropped by ``source_file``, never by id: a file that was read can
    mint the same deterministic id. An edge or hyperedge from a file that was read
    is dropped only when it points at an id that no kept chunk node, AST node or
    cached node still carries. A chunk with no ``coverage`` map at all did not
    follow the contract, so files it holds items for are not judged; with no map
    anywhere, nothing is. Returns ``(unread_files, dropped_item_count)``.
    """
    from graphify.detect import IMAGE_EXTENSIONS

    out_dir, root = Path(out_dir), Path(root)
    dispatched_file = out_dir / ".graphify_uncached.txt"
    if not dispatched_file.exists():
        return [], 0

    def full(src: str) -> Path:
        p = Path(src)
        return (p if p.is_absolute() else root / p).resolve()

    def key(src: str) -> str:
        return os.path.normcase(str(full(src)))

    chunks = {
        c: json.loads(c.read_text(encoding="utf-8"))
        for c in sorted(out_dir.glob(".graphify_chunk_*.json"))
    }
    if not any("coverage" in d for d in chunks.values()):
        # No chunk reports coverage at all (a producer predating the coverage
        # contract): there is nothing to judge a missing entry against.
        return [], 0
    covered: dict[str, int] = {}
    # A file with items in a chunk that carries no coverage map at all cannot be
    # judged: that chunk did not follow the contract, so its silence proves nothing.
    unjudged: set[str] = set()
    for d in chunks.values():
        if "coverage" not in d:
            unjudged |= {
                key(x["source_file"])
                for k in ("nodes", "edges", "hyperedges") for x in d.get(k) or []
                if x.get("source_file")
            }
        for src, n in (d.get("coverage") or {}).items():
            covered[key(src)] = max(covered.get(key(src), 0), int(n))

    dispatched = [line for line in dispatched_file.read_text(encoding="utf-8").splitlines() if line]
    unread = [
        f for f in dispatched
        if Path(f).suffix.lower() not in IMAGE_EXTENSIONS
        and covered.get(key(f), 0) == 0 and key(f) not in unjudged
        and full(f).is_file() and full(f).stat().st_size > 0
    ]
    if not unread:
        return [], 0
    gone = {key(f) for f in unread}

    def from_unread(item: dict) -> bool:
        return bool(item.get("source_file")) and key(item["source_file"]) in gone

    kept_ids = {n.get("id") for d in chunks.values() for n in d.get("nodes") or [] if not from_unread(n)}
    for other in (".graphify_ast.json", ".graphify_cached.json"):
        if (out_dir / other).exists():
            payload = json.loads((out_dir / other).read_text(encoding="utf-8"))
            kept_ids |= {n.get("id") for n in payload.get("nodes") or []}
    dangling = {n.get("id") for d in chunks.values() for n in d.get("nodes") or [] if from_unread(n)} - kept_ids

    dropped = 0
    for path, d in chunks.items():
        nodes = [n for n in d.get("nodes") or [] if not from_unread(n)]
        edges = [
            e for e in d.get("edges") or []
            if not from_unread(e) and e.get("source") not in dangling and e.get("target") not in dangling
        ]
        hyperedges = [
            h for h in d.get("hyperedges") or []
            if not from_unread(h) and not dangling & set(h.get("nodes") or [])
        ]
        removed = sum(len(d.get(k) or []) for k in ("nodes", "edges", "hyperedges")) - len(nodes) - len(edges) - len(hyperedges)
        if removed:
            d["nodes"], d["edges"], d["hyperedges"] = nodes, edges, hyperedges
            path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            dropped += removed
    return unread, dropped


def scope_semantic_result(
    result: dict,
    root: Path = Path("."),
    allowed_source_files: "Iterable[str | Path] | None" = None,
) -> tuple[set[str], int]:
    """Scope an extraction result in place to the files actually dispatched (#2926).

    Graph-side mirror of the ``allowed_source_files`` write-guard in
    :func:`save_semantic_cache` (#1757). A model can attribute stray
    nodes/edges to a corpus file that was not part of the current extraction
    batch; :func:`build_merge` derives its replace-set from the source_files
    present in the new chunks, so such a stray fragment would REPLACE that
    file's entire prior contribution in graph.json — while its manifest entry
    still says unchanged, so no later incremental run re-dispatches it and the
    loss is permanent until a full rebuild.

    Nodes and hyperedges whose ``source_file`` resolves outside
    ``allowed_source_files`` are dropped from ``result`` (mutated in place);
    items without a ``source_file`` pass through. An edge whose own
    ``source_file`` is outside the allowlist is kept when both endpoint ids are
    kept nodes (#2276). An edge or hyperedge that survives
    the scope filter but references a dropped node id is dropped too (#1916
    mirror), unless that id is also defined by a kept node (duplicate
    attribution must not be over-pruned).

    Path matching shares :func:`_semantic_source_matcher` with
    :func:`save_semantic_cache` (relative against ``root``, walked-path
    identity). That kept edge can still be skipped by the cache write.

    Returns ``(dropped_source_files, dropped_item_count)`` for logging;
    ``dropped_source_files`` holds the normalized ``source_file`` strings of
    every group that had at least one item removed.
    """
    if allowed_source_files is None:
        return set(), 0

    source_identity, normalize_value = _semantic_source_matcher(root)

    def _item_identity(item: dict) -> tuple[str | None, Path | None]:
        """(display form, walked identity) of an item's source_file."""
        src = item.get("source_file")
        if not src:
            return None, None
        norm = normalize_value(src)
        return norm, source_identity(norm)

    allowed_paths = {source_identity(str(path)) for path in allowed_source_files}

    def _hashable(value) -> bool:
        try:
            hash(value)
        except TypeError:
            return False
        return True

    dropped_files: set[str] = set()
    dropped_items = 0
    dropped_ids: set = set()
    kept_ids: set = set()
    for bucket in ("nodes", "edges", "hyperedges"):
        kept: list[dict] = []
        for item in result.get(bucket) or []:
            display, ident = _item_identity(item)
            if ident is not None and ident not in allowed_paths:
                if bucket == "edges":
                    src = item.get("source")
                    tgt = item.get("target")
                    # Nodes are processed first, so kept_ids is complete.
                    # An edge to a dropped id that is not also kept still falls
                    # through and is counted below (#2276).
                    if (
                        _hashable(src)
                        and _hashable(tgt)
                        and src in kept_ids
                        and tgt in kept_ids
                    ):
                        kept.append(item)
                        continue
                dropped_files.add(display)
                dropped_items += 1
                if bucket == "nodes" and item.get("id") is not None:
                    nid = item["id"]
                    if _hashable(nid):
                        dropped_ids.add(nid)
                continue
            if bucket == "nodes" and item.get("id") is not None and _hashable(item["id"]):
                kept_ids.add(item["id"])
            kept.append(item)
        result[bucket] = kept

    # A duplicate-attribution node (defined in a dropped AND a kept group)
    # survives the filter — don't prune references to it.
    dropped_ids -= kept_ids
    if dropped_ids:

        def edge_dangles(e: dict) -> bool:
            try:
                return e.get("source") in dropped_ids or e.get("target") in dropped_ids
            except TypeError:
                # Non-hashable endpoint from an untrusted result; leave it
                # to build-time validation rather than fail here.
                return False

        def hyperedge_dangles(h: dict) -> bool:
            try:
                return bool(dropped_ids & set(h.get("nodes") or []))
            except TypeError:
                return False

        result["edges"] = [e for e in result.get("edges") or [] if not edge_dangles(e)]
        result["hyperedges"] = [
            h for h in result.get("hyperedges") or [] if not hyperedge_dangles(h)
        ]

    return dropped_files, dropped_items

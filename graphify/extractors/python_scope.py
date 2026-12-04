"""Python parameter scoping shared by the AST extractor and the import resolver."""
from __future__ import annotations

from unicodedata import normalize

from graphify.extractors.base import _read_text


def _python_param_names(params_node, source: bytes) -> set[str]:
    """Plain parameter identifiers declared on a Python `parameters` node.

    Covers positional/keyword params plus `*args` / `**kwargs` and typed or
    default forms — anything that binds a local name the function body can shadow
    a module-level definition with.
    """
    out: set[str] = set()
    if params_node is None:
        return out
    for child in params_node.children:
        if child.type == "identifier":
            out.add(_read_text(child, source))
        elif child.type in (
            "typed_parameter",
            "default_parameter",
            "typed_default_parameter",
            "list_splat_pattern",
            "dictionary_splat_pattern",
        ):
            # The bound name is the first identifier child (the rest is type/default).
            name_n = child.child_by_field_name("name")
            if name_n is None:
                name_n = next(
                    (c for c in child.children if c.type == "identifier"), None
                )
            if name_n is not None:
                out.add(_read_text(name_n, source))
    return out


def _python_param_shadow_checker(source: bytes):
    """Return ``is_shadowed(call, name)``: does *name* at *call* read a parameter
    of an enclosing function?

    Walks outward the way Python resolves a free name. A function's parameters
    are visible only from its body: a default, annotation or decorator is
    evaluated in the scope around it. A nested ``def``/``class``, an import or
    ``global`` in a nearer scope rebinds the name, so the walk stops there and
    the ordinary lookup decides. A class body is visible only to code directly
    in it, never to its methods.
    """
    scopes: dict[int, tuple[set[str], set[str]]] = {}

    def rebound_names(body) -> set[str]:
        names: set[str] = set()
        pending = list(body.named_children)
        while pending:
            node = pending.pop()
            kind = node.type
            if kind in ("function_definition", "class_definition"):
                name = node.child_by_field_name("name")
                if name is not None:
                    names.add(normalize("NFKC", _read_text(name, source)))
            elif kind == "global_statement":
                names.update(normalize("NFKC", _read_text(c, source)) for c in node.named_children)
            elif kind in ("import_statement", "import_from_statement"):
                for item in node.children_by_field_name("name"):
                    alias = item.child_by_field_name("alias")
                    text = normalize("NFKC", _read_text(item if alias is None else alias, source))
                    names.add(text.split(".")[0] if kind == "import_statement" else text)
            elif kind != "lambda":
                pending.extend(node.named_children)
        return names

    def facts(scope, body) -> tuple[set[str], set[str]]:
        if scope.id not in scopes:
            params = scope.child_by_field_name("parameters")
            scopes[scope.id] = (
                {normalize("NFKC", name) for name in _python_param_names(params, source)}, rebound_names(body),
            )
        return scopes[scope.id]

    def is_shadowed(call, name: str) -> bool:
        name = normalize("NFKC", name)
        node = call
        nearest = True
        while (parent := node.parent) is not None:
            if parent.type in ("function_definition", "class_definition"):
                body = parent.child_by_field_name("body")
                if node == body:
                    is_function = parent.type == "function_definition"
                    if is_function or nearest:
                        params, rebound = facts(parent, body)
                        if name in rebound:
                            return False
                        if is_function and name in params:
                            return True
                    nearest = False
            node = parent
        return False

    return is_shadowed


def _python_proven_module_calls(source: bytes, *, parsed_module=None) -> set[tuple[str, str]]:
    """Find simple module-time calls known to run before a later rebinding.

    Only a direct top-level call to a no-argument function whose entire body is
    one direct call is modelled. Unknown effects invalidate current bindings.
    This deliberately does not infer arbitrary interprocedural execution.
    """
    import ast

    try:
        if parsed_module is False:
            raise SyntaxError("host parser rejected source")
        root = parsed_module if parsed_module is not None else ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    functions = {}
    evidence = set()
    definition_counts = {}
    for statement in root.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definition_counts[statement.name] = definition_counts.get(statement.name, 0) + 1
    for statement in root.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            signature = [statement.args, *([statement.returns] if statement.returns else [])]
            has_signature_call = any(isinstance(node, ast.Call) for part in signature for node in ast.walk(part))
            if not statement.decorator_list and not statement.args.defaults and not any(statement.args.kw_defaults) and not has_signature_call:
                functions[statement.name] = statement
            else:
                functions.clear()
            continue
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            call = statement.value
            fn = functions.get(call.func.id) if isinstance(call.func, ast.Name) else None
            body = fn.body if isinstance(fn, ast.FunctionDef) else []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body = body[1:]
            if (isinstance(fn, ast.FunctionDef) and definition_counts[fn.name] == 1
                    and not call.args and not call.keywords
                    and not fn.args.posonlyargs and not fn.args.args and not fn.args.kwonlyargs and len(body) == 1):
                inner_stmt = body[0]
                inner = inner_stmt.value if isinstance(inner_stmt, (ast.Expr, ast.Return)) else None
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
                        and inner.func.id in functions and definition_counts.get(inner.func.id) == 1):
                    evidence.add((fn.name, inner.func.id))
            # Any call could rebind globals through code not modelled here.
            functions.clear()
            continue
        if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
            targets = (statement.targets if isinstance(statement, (ast.Assign, ast.Delete))
                       else [statement.target])
            for target in targets:
                for node in ast.walk(target):
                    if isinstance(node, ast.Name):
                        functions.pop(node.id, None)
            pending = [statement.value] if hasattr(statement, "value") and statement.value is not None else []
            while pending:
                node = pending.pop()
                if isinstance(node, ast.GeneratorExp):
                    pending.append(node.generators[0].iter)
                    continue
                if isinstance(node, ast.Lambda):
                    pending.extend(node.args.defaults)
                    pending.extend(default for default in node.args.kw_defaults if default is not None)
                    continue
                if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
                    functions.pop(node.target.id, None)
                pending.extend(ast.iter_child_nodes(node))
            if any(isinstance(n, ast.Call) for n in ast.walk(statement)):
                functions.clear()
            continue
        # Imports and other unmodelled statements may execute arbitrary code.
        functions.clear()
    return evidence


def _python_proven_later_import_calls(source: bytes, earlier: set[tuple[str, str]], *, parsed_module=None) -> dict[tuple[str, str], list[tuple[int, str, str]]]:
    """Recognise a bounded second activation after an explicit import.

    The import and calls may be separated by simple constant assignments,
    and the previous local target must have a side-effect-free, constant body.
    More complicated execution is left unresolved rather than guessed.
    """
    import ast

    try:
        if parsed_module is False:
            raise SyntaxError("host parser rejected source")
        root = parsed_module if parsed_module is not None else ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    definitions = {node.name: node for node in root.body if isinstance(node, ast.FunctionDef)}
    result = {}
    for caller, target in earlier:
        caller_definition = definitions.get(caller)
        if caller_definition is None:
            continue
        caller_body = caller_definition.body
        if caller_body and isinstance(caller_body[0], ast.Expr) and isinstance(caller_body[0].value, ast.Constant) and isinstance(caller_body[0].value.value, str):
            caller_body = caller_body[1:]
        caller_expression = caller_body[0] if len(caller_body) == 1 else None
        caller_call = caller_expression.value if isinstance(caller_expression, (ast.Expr, ast.Return)) else None
        if (not isinstance(caller_call, ast.Call)
                or any(not isinstance(argument, ast.Constant) for argument in caller_call.args)
                or any(keyword.arg is None or not isinstance(keyword.value, ast.Constant)
                       for keyword in caller_call.keywords)):
            continue
        def harmless(statement):
            if isinstance(statement, ast.Pass):
                return True
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                return True
            if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Constant):
                return all(isinstance(item, ast.Name) and item.id not in (caller, target)
                           for item in statement.targets)
            return False

        def direct_activation(statement):
            return (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
                    and isinstance(statement.value.func, ast.Name) and statement.value.func.id == caller
                    and not statement.value.args and not statement.value.keywords)

        original = definitions.get(target)
        if original is None or original.decorator_list or original.args.defaults or any(original.args.kw_defaults):
            continue
        body = original.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            body = body[1:]
        if len(body) != 1 or not (isinstance(body[0], ast.Pass) or
                                  isinstance(body[0], ast.Return) and isinstance(body[0].value, ast.Constant)):
            continue
        for index, statement in enumerate(root.body[:-1]):
            if not isinstance(statement, ast.ImportFrom) or index == 0:
                continue
            aliases = [alias for alias in statement.names if (alias.asname or alias.name) == target]
            if len(aliases) != 1:
                continue
            if any((alias.asname or alias.name) == caller for alias in statement.names):
                continue
            previous_index = index - 1
            safe_activations = 0
            while previous_index >= 0 and (harmless(root.body[previous_index]) or direct_activation(root.body[previous_index])):
                safe_activations += int(direct_activation(root.body[previous_index]))
                previous_index -= 1
            if not safe_activations:
                continue
            previous_calls = [node for node in root.body[:index]
                              if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                              and isinstance(node.value.func, ast.Name) and node.value.func.id == caller]
            if len(previous_calls) != safe_activations:
                continue
            next_index = index + 1
            while next_index < len(root.body) and harmless(root.body[next_index]):
                next_index += 1
            if next_index < len(root.body) and direct_activation(root.body[next_index]):
                result.setdefault((caller, target), []).append((statement.level, statement.module or "", aliases[0].name))
    return result


def _python_module_binding_kinds(source: bytes, *, include_lines: bool = False, parsed_module=None, fallback_node=None):
    """Conservatively classify final module bindings without entering inner scopes."""
    import ast

    try:
        if parsed_module is False:
            raise SyntaxError("host parser rejected source")
        root = parsed_module if parsed_module is not None else ast.parse(source)
    except (SyntaxError, ValueError):
        # The host interpreter may not support syntax parsed by tree-sitter.
        # Do not let an unanalysed module import fall through to a project
        # callable. Other names remain available to the ordinary resolver.
        bindings = {}
        pending = list(fallback_node.named_children) if fallback_node is not None else []
        while pending:
            node = pending.pop()
            if node.type in ("function_definition", "class_definition", "lambda"):
                continue
            if node.type in ("import_statement", "import_from_statement"):
                past_import = False
                for child in node.children:
                    if child.type == "import":
                        past_import = True
                    elif past_import and child.type == "aliased_import":
                        alias = child.child_by_field_name("alias")
                        if alias is not None:
                            bindings[normalize("NFKC", _read_text(alias, source))] = "ambiguous"
                    elif past_import and child.type == "dotted_name":
                        name = _read_text(child, source)
                        bindings[normalize("NFKC", name.split(".")[0 if node.type == "import_statement" else -1])] = "ambiguous"
                continue
            pending.extend(node.named_children)
        return (bindings, {}, {}) if include_lines else bindings
    bindings: dict[str, str] = {}
    binding_lines: dict[str, int] = {}
    binding_offsets: dict[str, int] = {}
    lines = source.splitlines(keepends=True)
    line_offsets = [0]
    for line in lines:
        line_offsets.append(line_offsets[-1] + len(line))

    def names(target):
        return {node.id for node in ast.walk(target)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}

    def writes(statement):
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return {statement.name: "definition"}
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            return {alias.asname or (alias.name.split(".")[0] if isinstance(statement, ast.Import)
                                     else alias.name):
                    "module" if isinstance(statement, ast.Import) else "import"
                    for alias in statement.names if alias.name != "*"}
        if isinstance(statement, ast.AnnAssign) and statement.value is None:
            return {}
        if isinstance(statement, ast.Delete):
            return {node.id: "dynamic" for target in statement.targets
                    for node in ast.walk(target)
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Del)}
        if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            return {name: "dynamic" for target in targets for name in names(target)}
        if isinstance(statement, ast.Expr):
            result = set()
            pending = [statement.value]
            while pending:
                node = pending.pop()
                if isinstance(node, ast.GeneratorExp):
                    pending.append(node.generators[0].iter)
                    continue
                if isinstance(node, ast.Lambda):
                    pending.extend(node.args.defaults)
                    pending.extend(default for default in node.args.kw_defaults if default is not None)
                    continue
                if isinstance(node, ast.NamedExpr):
                    result.update(names(node.target))
                pending.extend(ast.iter_child_nodes(node))
            return {name: "dynamic" for name in result}
        return {}

    def uncertain(statement):
        result: set[str] = set()
        if isinstance(statement, (ast.MatchAs, ast.MatchStar)) and statement.name:
            result.add(statement.name)
        if isinstance(statement, ast.MatchMapping) and statement.rest:
            result.add(statement.rest)
        if isinstance(statement, ast.ExceptHandler) and statement.name:
            result.add(statement.name)
        if isinstance(statement, (ast.For, ast.AsyncFor)):
            result.update(names(statement.target))
        if isinstance(statement, (ast.With, ast.AsyncWith)):
            for item in statement.items:
                if item.optional_vars is not None:
                    result.update(names(item.optional_vars))
        for child in ast.iter_child_nodes(statement):
            if isinstance(child, ast.stmt):
                result.update(writes(child))
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    result.update(uncertain(child))
            elif isinstance(child, ast.expr):
                pending = [child]
                while pending:
                    expression = pending.pop()
                    if isinstance(expression, ast.GeneratorExp):
                        pending.append(expression.generators[0].iter)
                        continue
                    if isinstance(expression, ast.Lambda):
                        pending.extend(expression.args.defaults)
                        pending.extend(default for default in expression.args.kw_defaults if default is not None)
                        continue
                    if isinstance(expression, ast.NamedExpr):
                        result.update(names(expression.target))
                    pending.extend(ast.iter_child_nodes(expression))
            else:
                result.update(uncertain(child))
        return result

    def scan(statements):
        for statement in statements:
            # Assignment expressions inside evaluated conditions and values
            # bind in this scope, but those inside lambdas are deferred.
            pending = [child for child in ast.iter_child_nodes(statement) if isinstance(child, ast.expr)]
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                pending.extend(statement.args.defaults)
                pending.extend(default for default in statement.args.kw_defaults if default is not None)
                arguments = [*statement.args.posonlyargs, *statement.args.args, *statement.args.kwonlyargs]
                arguments.extend(arg for arg in (statement.args.vararg, statement.args.kwarg) if arg is not None)
                pending.extend(arg.annotation for arg in arguments if arg.annotation is not None)
            elif isinstance(statement, ast.ClassDef):
                pending.extend(keyword.value for keyword in statement.keywords)
            while pending:
                expression = pending.pop()
                if isinstance(expression, ast.GeneratorExp):
                    pending.append(expression.generators[0].iter)
                    continue
                if isinstance(expression, ast.Lambda):
                    pending.extend(expression.args.defaults)
                    pending.extend(default for default in expression.args.kw_defaults if default is not None)
                    continue
                if isinstance(expression, ast.NamedExpr):
                    bindings.update({name: "dynamic" for name in names(expression.target)})
                pending.extend(ast.iter_child_nodes(expression))
            direct = writes(statement)
            if direct:
                bindings.update(direct)
                binding_lines.update({name: statement.lineno for name in direct})
                binding_offsets.update({name: line_offsets[statement.lineno - 1] + statement.col_offset
                                        for name in direct})
            elif isinstance(statement, ast.If) and isinstance(statement.test, ast.Constant) and isinstance(statement.test.value, bool):
                scan(statement.body if statement.test.value else statement.orelse)
            elif isinstance(statement, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                        ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.Match)):
                bindings.update({name: "ambiguous" for name in uncertain(statement)})

    scan(root.body)
    return (bindings, binding_lines, binding_offsets) if include_lines else bindings


def _python_lambda_parameter_shadows(node, name: str, source: bytes) -> bool:
    """A lambda parameter binds only within its body, not its defaults."""
    while (parent := node.parent) is not None:
        if parent.type in ("function_definition", "class_definition", "module"):
            return False
        if (parent.type == "lambda" and node == parent.child_by_field_name("body")
                and normalize("NFKC", name) in {normalize("NFKC", param) for param in
                    _python_param_names(parent.child_by_field_name("parameters"), source)}):
            return True
        node = parent
    return False

"""Find a reviewed dictionary in a test file and wrap it. Reads the file, never runs it."""

import ast


def _names_field(node: ast.AST, field: str, line: int) -> bool:
    """Whether this dictionary or dict(...) call sets the field on the given line."""
    if isinstance(node, ast.Dict):
        return any(
            isinstance(key, ast.Constant) and key.value == field and key.lineno == line
            for key in node.keys
        )
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        return any(word.arg == field and word.lineno == line for word in node.keywords)
    return False


def wrap(source: str, line: int, field: str) -> str:
    """Pass one dictionary through auditor_wrap.answer. Line numbers stay the same."""
    found = [node for node in ast.walk(ast.parse(source)) if _names_field(node, field, line)]
    if len(found) != 1:
        raise ValueError(
            f"expected one dictionary with {field!r} on line {line}, found {len(found)}"
        )
    (node,) = found
    # Python counts columns in UTF-8 bytes.
    lines = source.encode().splitlines(keepends=True)
    first, last = node.lineno - 1, node.end_lineno - 1
    end, start = node.end_col_offset, node.col_offset
    lines[last] = lines[last][:end] + b")" + lines[last][end:]
    opening = b'__import__("auditor_wrap").answer('
    lines[first] = lines[first][:start] + opening + lines[first][start:]
    return b"".join(lines).decode()

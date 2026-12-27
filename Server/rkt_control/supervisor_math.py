"""Bounded calculator for arithmetic claims in a model draft.

Expressions are interpreted as data. Neither Python code nor SymPy parsing
functions are used to evaluate a supplied string.
"""
import ast
from fractions import Fraction
import operator
import re


_NUMBER = r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?'
_PUNCTUATION = r'[()+*/^%\-]'
_TRANSLATION = str.maketrans({'−': '-', '×': '*', '÷': '/', '·': '*', ' ': ' '})
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}


def _matcher(extension=''):
    token = f'(?:{_NUMBER}|{_PUNCTUATION}{extension})'
    expression = rf'{token}(?:[ \t]*{token}){{0,47}}'
    return (
        re.compile(rf'(?<![\w.,()+*/^%\-])({expression})[ \t]*$'),
        re.compile(rf'[ \t]*({expression})(?![\w.,()+*/^%\-])'),
    )


_NUMERIC = _matcher()
_WITH_ROOT = _matcher(r'|sqrt\b')
_IDENTITY = _matcher(r'|[xyz]\b')


def _value(node, source, sympy=None, symbolic=False):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        literal = source[node.col_offset:node.end_col_offset]
        if not re.fullmatch(_NUMBER, literal):
            raise ValueError('unsupported literal')
        value = Fraction(literal)
        if sympy:
            return sympy.Rational(value.numerator, value.denominator)
        return value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _value(node.operand, source, sympy, symbolic)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left = _value(node.left, source, sympy, symbolic)
        right = _value(node.right, source, sympy, symbolic)
        if isinstance(node.op, ast.Pow):
            if right not in range(-12, 13) or symbolic and right < 0:
                raise ValueError('unsupported exponent')
            value = left ** int(right)
        elif type(node.op) in _OPS:
            if symbolic and (isinstance(node.op, ast.Mod) or
                             isinstance(node.op, ast.Div) and right.free_symbols):
                raise ValueError('only polynomial identities are supported')
            value = _OPS[type(node.op)](left, right)
        else:
            raise ValueError('unsupported operator')
        if isinstance(value, Fraction) and max(value.numerator.bit_length(),
                                               value.denominator.bit_length()) > 8192:
            raise ValueError('result too large')
        return value
    if symbolic and isinstance(node, ast.Name) and node.id in ('x', 'y', 'z'):
        return sympy.Symbol(node.id)
    if (sympy and not symbolic and isinstance(node, ast.Call) and
            isinstance(node.func, ast.Name) and node.func.id == 'sqrt' and
            len(node.args) == 1 and not node.keywords):
        value = _value(node.args[0], source)
        if value < 0 or max(value.numerator.bit_length(), value.denominator.bit_length()) > 48:
            raise ValueError('square root outside calculator bounds')
        return sympy.sqrt(sympy.Rational(value.numerator, value.denominator))
    raise ValueError('unsupported expression')


def _parse(expression, sympy, symbolic):
    source = expression.replace('^', '**')
    root = ast.parse(source, mode='eval').body
    nodes = list(ast.walk(root))
    if len(nodes) > 36 or sympy and sum(isinstance(n, ast.Pow) for n in nodes) > 1:
        raise ValueError('expression too complex')
    result = _value(root, source, sympy, symbolic)
    if sympy and result.is_finite is False:
        raise ValueError('non-finite result')
    return result


def _comparison(line, marker, sympy):
    index = marker.start()
    symbolic = marker.group() == '≡'
    if symbolic and not sympy:
        return None
    matcher = _IDENTITY if symbolic else _WITH_ROOT if sympy else _NUMERIC
    left = matcher[0].search(line[:index])
    right = matcher[1].match(line[index + 1:])
    if not left or not right:
        return None
    lhs, rhs = left[1].strip(), right[1].strip()
    # Reject suffixes of unsupported operators, arguments and assignments.
    prefix = line[:left.start()].rstrip()
    suffix = line[index + 1 + right.end():].lstrip()
    if (prefix.endswith(('(', '/', '*', '^', '<', '>', '!', '≈')) or
            suffix.startswith((')', '/', '*', '^', '<', '>', '%', '+', '-')) or
            lhs.startswith(('+', '-')) and prefix and (prefix[-1].isalnum() or prefix[-1] == ')')):
        return None
    if max(len(lhs), len(rhs)) > 96:
        return None
    backend = sympy if symbolic or 'sqrt' in lhs or 'sqrt' in rhs else None
    try:
        actual = _parse(lhs, backend, symbolic)
        stated = _parse(rhs, backend, symbolic)
        if backend:
            diff = backend.expand(actual - stated)
            mismatch = diff != 0 if symbolic else diff.is_zero is False
            exact = str(backend.expand(actual))
        else:
            mismatch = actual != stated
            exact = str(actual)
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError):
        return None
    if mismatch:
        return {'expression': lhs, 'reported': rhs, 'exact': exact}
    return None


def arithmetic(draft, mode='balanced'):
    """Find exact mismatches. Do not interpret approximations or solve equations."""
    sympy = None
    if mode == 'deep':
        try:
            import sympy
        except ImportError:
            pass
    mismatches = []
    checked = 0
    fenced = False
    for line in draft[:12000].translate(_TRANSLATION).splitlines():
        if line.lstrip().startswith(('```', '~~~')):
            fenced = not fenced
        if fenced or len(line) > 400:
            continue
        for marker in re.finditer(r'(?<![=<>!])=(?!=)|≡', line):
            result = _comparison(line, marker, sympy)
            if result and result not in mismatches:
                mismatches.append(result)
            checked += 1
            if checked >= 20:
                return mismatches
    return mismatches

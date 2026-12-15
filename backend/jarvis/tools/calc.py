"""정확한 계산: 말로 하는 암산 대신 실제로 계산한다."""

import ast
import operator
from datetime import date, timedelta
from decimal import Decimal, getcontext

from . import mcp

getcontext().prec = 50
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}


def _ev(n: ast.AST) -> Decimal:
    if isinstance(n, ast.Constant) and type(n.value) in (int, float):
        return Decimal(str(n.value))
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
        return -_ev(n.operand) if isinstance(n.op, ast.USub) else _ev(n.operand)
    if isinstance(n, ast.BinOp):
        a, b = _ev(n.left), _ev(n.right)
        if isinstance(n.op, ast.Pow):
            if abs(b) > 1000 or abs(a) > 10 ** 12:
                raise ValueError("너무 큰 거듭제곱")
            return a ** b
        if type(n.op) in OPS:
            return OPS[type(n.op)](a, b)
    raise ValueError("숫자와 + - * / // % ** 괄호만 쓸 수 있음")


def evaluate(expression: str) -> str:
    v = _ev(ast.parse(expression.replace(",", "").replace("×", "*").replace("÷", "/").replace("^", "**").strip(), mode="eval").body)
    return f"{v:,.0f}" if v == v.to_integral_value() and abs(v) < Decimal(10) ** 45 else f"{v:,.10f}".rstrip("0") if abs(v) >= Decimal("0.0001") else f"{v:.10E}"


@mcp.tool()
def calculate(expression: str) -> str:
    """Exact arithmetic. Use for every calculation beyond trivial mental math (multi-digit multiplication, percentages, interest, averages, unit
    conversion). expression: numbers with + - * / // % ** and parentheses, e.g. '10000000 * 1.042 ** 7'."""
    if len(expression) > 500:
        return "식이 너무 길어요."
    try:
        return evaluate(expression)
    except ZeroDivisionError:
        return "0으로 나눌 수 없어요."
    except Exception as e:
        return f"계산할 수 없는 식이에요: {str(e)[:100]}"


@mcp.tool()
def date_calc(start: str, end: str = "", add_days: int = 0) -> dict | str:
    """Exact date math. start/end: 'YYYY-MM-DD'. With end: number of days between. Without end: the date add_days after start. Returns weekdays too."""
    w = "월화수목금토일"
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end) if end else a + timedelta(days=add_days)
    except (ValueError, OverflowError) as e:
        return f"날짜를 계산할 수 없어요: {str(e)[:80]}"
    return {"start": f"{a} {w[a.weekday()]}요일", "end": f"{b} {w[b.weekday()]}요일", "days_between": (b - a).days}

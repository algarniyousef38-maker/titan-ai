import ast
from pathlib import Path
from app.broker_gateway import ReadOnlyMarketGateway

FORBIDDEN={'place_order','submit_order','execute_trade','create_order','withdraw','transfer','send_order','cancel_order'}

def test_no_execution_functions():
    for path in (Path(__file__).resolve().parents[1]/'app').rglob('*.py'):
        tree=ast.parse(path.read_text(encoding='utf-8'))
        assert not any(isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in FORBIDDEN for n in ast.walk(tree))
    assert all(not hasattr(ReadOnlyMarketGateway(),name) for name in FORBIDDEN)

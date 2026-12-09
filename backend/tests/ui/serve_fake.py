"""Serve the dashboard against a fake-data runtime for browser tests (no network, paper only).
Usage: python tests/ui/serve_fake.py <port> <token_file>"""
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import tempfile  # noqa: E402

import uvicorn  # noqa: E402
from fakes import DictSecrets, FakeBinance, FakeStooq  # noqa: E402

from titan.api.server import create_app  # noqa: E402
from titan.company.runtime import CompanyRuntime  # noqa: E402

port, tok_file = int(sys.argv[1]), sys.argv[2]
rt = CompanyRuntime(tempfile.mkdtemp(), binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=3)
rt.cycle()
pathlib.Path(tok_file).write_text(rt.owner_token)
uvicorn.run(create_app(rt, start_loop=False), host="127.0.0.1", port=port, log_level="warning")

"""Agent loop mechanics against a scripted fake Anthropic client (no network, no key)."""

import json
import sys
import types
from pathlib import Path

import pytest

from supply_ladder_report import agents


class Blk:
    def __init__(self, **kw):
        self.__dict__.update(kw)
    def model_dump(self, exclude_none=True):
        return {k: v for k, v in self.__dict__.items()}


def fake_client(script):
    calls = []
    class Messages:
        def create(self, **kw):
            calls.append(json.loads(json.dumps(kw["messages"], default=str)))
            kind, payload = script.pop(0)
            usage = types.SimpleNamespace(input_tokens=10, output_tokens=5, cache_creation_input_tokens=0, cache_read_input_tokens=0)
            if kind == "tool":
                name, inp = payload
                return types.SimpleNamespace(content=[Blk(type="tool_use", id=f"t{len(calls)}", name=name, input=inp)], stop_reason="tool_use", usage=usage)
            return types.SimpleNamespace(content=[Blk(type="text", text=payload)], stop_reason="end_turn", usage=usage)
    return types.SimpleNamespace(messages=Messages()), calls


def install(monkeypatch, script):
    client, calls = fake_client(script)
    mod = types.SimpleNamespace(Anthropic=lambda **kw: client)
    monkeypatch.setitem(sys.modules, "anthropic", mod)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    return calls


LEDGER = {"ticker": "TEST", "as_of": "2026-12-04", "shares": {"os": 1000, "float_hi": 900}, "lots": [], "capacity": [],
          "standstills": [], "catalysts": [], "compliance": [], "splits": []}


def test_extract_loop_writes_ledger(tmp_path, monkeypatch):
    (tmp_path / "passages.md").write_text("cover: 1000 shares outstanding")
    calls = install(monkeypatch, [("tool", ("read_file", {"path": "passages.md"})),
                                  ("tool", ("write_ledger", {"content": json.dumps(LEDGER)})),
                                  ("text", "done")])
    out = agents.extract("TEST", "2026-12-04", tmp_path, verbose=False)
    assert out == "done"
    assert json.loads((tmp_path / "ledger.json").read_text())["ticker"] == "TEST"
    assert "1000 shares outstanding" in json.dumps(calls[1])          # tool result reached the model
    assert json.dumps(calls[-1]).count("cache_control") == 1          # one rolling breakpoint on the newest message


def test_sandbox_blocks_escape_and_bad_json(tmp_path):
    box = agents.Sandbox(tmp_path)
    assert box.run("read_file", {"path": "../x"}).startswith("ERROR")
    assert box.run("write_ledger", {"content": "{not json"}).startswith("ERROR")
    assert not (tmp_path / "ledger.json").exists()
    (tmp_path / "ledger.json").write_text(json.dumps(LEDGER))
    assert "occurs 0 times" in box.run("edit_ledger", {"old_string": "nope", "new_string": "x"})
    assert "edited" in box.run("edit_ledger", {"old_string": '"os": 1000', "new_string": '"os": 1200'})
    assert json.loads((tmp_path / "ledger.json").read_text())["shares"]["os"] == 1200


def test_turn_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "MAX_TURNS", 3)
    install(monkeypatch, [("tool", ("list_dir", {"path": "."}))] * 5)
    with pytest.raises(SystemExit):
        agents.extract("TEST", "2026-12-04", tmp_path, verbose=False)

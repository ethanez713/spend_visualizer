"""The LLM stage's guards: swallow runtime errors, but NEVER a Ctrl+C; keep the answers
that did arrive; say so when transaction text would leave the machine.

Swallowing KeyboardInterrupt would let an aborted audit "complete" with no LLM
review while still stamping rows as audited — silently skipping them forever.
"""
from types import SimpleNamespace

import pytest

from src import llm as llm_module
from src.llm import CategoryAudit, CategoryDecision, CategoryLLM


def _llm_raising(exc: BaseException) -> CategoryLLM:
    llm = CategoryLLM()
    llm._categorize_inner = lambda items: (_ for _ in ()).throw(exc)  # type: ignore[method-assign]
    return llm


def given_runtime_error_when_categorize_then_skips_and_returns_empty(capsys):
    llm = _llm_raising(ValueError("boom"))
    assert llm.categorize([{"row_index": 0}]) == {}
    assert "skipping LLM stage" in capsys.readouterr().out


def given_keyboard_interrupt_when_categorize_then_propagates():
    llm = _llm_raising(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        llm.categorize([{"row_index": 0}])


@pytest.fixture
def ask(monkeypatch):
    """Run the real batching over a fake model; ``answer(row_index)`` returns the index the
    model labels its answer with, or raises."""
    instructor = pytest.importorskip("instructor")
    pytest.importorskip("openai")

    def _ask(n_rows, answer):
        indices = iter(range(n_rows))

        def create(**_kwargs):
            return CategoryAudit(decisions=[CategoryDecision(
                row_index=answer(next(indices)), primary="TRAVEL", detailed="TRAVEL_FLIGHTS",
                changed=True, confidence="HIGH", reason="r")])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(instructor, "from_openai", lambda *a, **k: client)
        monkeypatch.setattr(llm_module, "LLM_BATCH_SIZE", 1)
        stage = CategoryLLM()
        monkeypatch.setattr(stage, "_ensure_ready", lambda: True)
        return stage.categorize([{"row_index": i} for i in range(n_rows)]), stage.ran_ok
    return _ask


def given_answer_labelled_with_another_row_when_categorized_then_dropped(ask):
    decisions, _ = ask(2, lambda row: 1)

    assert list(decisions) == [1]


def given_one_failing_row_when_categorized_then_others_kept_and_stage_not_complete(ask):
    def answer(row):
        if row == 1:
            raise ValueError("unparseable")
        return row

    decisions, ran_ok = ask(3, answer)

    assert sorted(decisions) == [0, 2]
    assert ran_ok is False


def given_model_that_keeps_failing_when_categorized_then_it_stops_asking(ask):
    asked = []

    def answer(row):
        asked.append(row)
        raise TimeoutError

    ask(50, answer)

    assert len(asked) == llm_module.MAX_CONSECUTIVE_FAILURES


@pytest.mark.parametrize("host, warns", [
    ("http://localhost:11434", False), ("http://[::1]:11434", False),
    ("http://localhost.example.com:11434", True), ("http://10.0.0.5:11434", True)])
def given_host_when_constructed_then_warns_unless_loopback(host, warns, capsys):
    CategoryLLM(host=host)
    assert ("NOT local" in capsys.readouterr().err) is warns

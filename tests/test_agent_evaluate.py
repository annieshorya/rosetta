"""Scoring in plain code. The LLM judges need a workspace and are not tested here."""

import pytest

from rosetta.agent.evaluate import build_dataset, load_questions, missing_tools, missing_values, score_risk_rule


@pytest.mark.parametrize(
    ("answer", "value", "present"),
    [
        ("They spend $46.73 a month.", "46.73", True),
        ("They spend about $47 a month.", "46.73", True),
        ("They spend about $50 a month.", "46.73", False),
        ("Billed 1,559.30 AUD.", "1559.30", True),
        ("Usage is down 95.3%.", "-95.3", True),
        ("There are 130 customers.", "130", True),
        ("There are 131 customers.", "130", False),
        ("A small business customer.", "small_business", True),
        ("The risk is higher than average.", "high", False),
        ("Risk band: High.", "high", True),
    ],
)
def test_expected_values_are_found_in_answers(answer, value, present):
    assert (missing_values(answer, [value]) == []) is present


def test_tool_names_are_compared_without_catalog_and_schema():
    assert missing_tools(["rosetta__ai__get_usage_trend"], ["get_usage_trend"]) == []
    assert missing_tools([], ["get_usage_trend"]) == ["get_usage_trend"]


def test_risk_rule_scores():
    assert score_risk_rule({1, 2, 3, 4}, {3, 4, 5}) == {
        "flagged": 4, "truly_at_risk": 3, "found": 2, "precision": 0.5, "recall": 0.667,
    }
    assert score_risk_rule(set(), {1})["precision"] == 0.0


def test_a_question_whose_sql_finds_nothing_is_an_error():
    question = {"id": "q", "kind": "lookup", "question": "x", "tools": [], "facts": [{"sql": "s", "fact": "{value}"}]}
    with pytest.raises(ValueError, match="q: expected one value"):
        build_dataset([question], lambda sql: [])


def test_bad_question_files_are_refused(tmp_path):
    path = tmp_path / "q.yaml"
    path.write_text(
        "questions:\n  - {id: a, kind: riddle, question: 'Who is {customer}?', tools: [drop_table], facts: []}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as err:
        load_questions(path)
    for problem in ("unknown kind", "unknown tool", "at least one fact", "go together"):
        assert problem in str(err.value)

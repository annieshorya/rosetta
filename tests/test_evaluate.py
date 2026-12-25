from rosetta.semantic.evaluate import load_answer_key, score, summary_lines
from semantic_fixtures import ROOT

KEY = load_answer_key(ROOT / "eval" / "mapping_answer_key.yaml")


def perfect():
    """The best answers the model can give: it has no category for free text that mixes several kinds."""
    return [
        {"table": t, "column": c, "target": a["maps_to"][-1], "confidence": 0.9,
         "pii_category": "name" if a["pii"] == "multiple" else a["pii"]}
        for (t, c), a in KEY.items()
    ]


def test_answer_key_size():
    assert len(KEY) == 38
    assert sum(a["pii"] != "none" for a in KEY.values()) == 11


def test_perfect_proposals_score_full_marks():
    result = score(perfect(), KEY)
    assert result["mapping_accuracy"] == 1.0
    assert result["pii_recall"] == 1.0 and result["pii_precision"] == 1.0
    assert result["low_confidence"] == 0


def test_missed_and_false_pii_are_counted_separately():
    found = perfect()
    for p in found:
        if p["column"] == "suburb":
            p["pii_category"] = "none"  # a miss
        if p["column"] == "state":
            p["pii_category"] = "address"  # a false alarm
        if p["column"] == "postcode":
            p["pii_category"] = "name"  # flagged, wrong category
    result = score(found, KEY)
    assert result["pii_flagged"] == 10 and result["pii_recall"] == 0.909
    assert result["pii_category_correct"] == 8  # and the free text, which has no exact answer
    assert result["false_pii"] == 1 and result["pii_precision"] == 0.909


def test_an_unreadable_answer_is_not_a_flag():
    found = perfect()
    for p in found:
        if p["column"] in ("email", "due_date"):
            p["pii_category"] = ""
    result = score(found, KEY)
    assert result["pii_flagged"] == 10  # email no longer counts as found
    assert result["false_pii"] == 0  # due_date is not a false alarm either


def test_missing_and_wrong_mappings():
    found = [p for p in perfect() if p["column"] != "opened"]
    found[0]["target"] = "unmapped"
    result = score(found, KEY)
    assert result["proposals_missing"] == 1
    assert result["mapping_correct"] == 36
    assert "Mappings correct: 36 of 38 (95%)" in summary_lines(result)

from __future__ import annotations

from core.library import DEFAULT_ICP, DEFAULT_LIBRARY, definitions
from core.score import Firmographics, FoundSignal, Icp, formula_text, score_account

DEFS = definitions(DEFAULT_LIBRARY)  # §15: HubSpot 30, Intercom 15, GTM 5; integrates
ICP = Icp(10, 100, 20, DEFAULT_ICP["firmographics"])  # HubSpot/Salesforce; disqualify SF


def found(*techs, new=()):
    return [FoundSignal(t, f"evidence for {t}", f"https://x.com/#{t}", t in new) for t in techs]


def labels(result):
    return {r.kind: r for r in result.reasons}


def test_targets_plus_integration_bonus():
    r = score_account(DEFS, found("HubSpot", "Intercom"), ICP)
    # 30 + 15 + integration 10; firmographics unknown -> 0 each
    assert r.score == 55
    assert labels(r)["integration"].points == 10
    targets = {x.technology: x for x in r.reasons if x.kind == "target"}
    assert set(targets) == {"HubSpot", "Intercom"}
    assert targets["HubSpot"].points == 30
    assert targets["HubSpot"].evidence == "evidence for HubSpot"


def test_disqualify_penalty_applies_once():
    r = score_account(DEFS, found("HubSpot", "Salesforce"), ICP)
    # 30 + integration 10 (HubSpot, Salesforce) - 100
    assert r.score == -60
    assert labels(r)["disqualify"].points == -100
    assert labels(r)["disqualify"].technology == "Salesforce"


def test_new_signal_bonus_only_for_library_techs():
    assert score_account(DEFS, found("Intercom", new=("Intercom",)), ICP).score == 15 + 20
    # a newly seen tech outside the library earns nothing
    assert score_account(DEFS, found("Intercom", "Stripe", new=("Stripe",)), ICP).score == 15


def test_firmographic_fit_points_and_reasons():
    firmo = Firmographics(employees=120, country="IN", industry=None)
    r = score_account(DEFS, found("Google Tag Manager"), ICP, firmo)
    assert r.score == 5 + 10 + 10
    firmo_labels = [x.label for x in r.reasons if x.kind == "firmographic"]
    assert "120 employees (in 20–500)" in firmo_labels
    assert "Country IN is in ICP" in firmo_labels

    outside = score_account(DEFS, [], ICP, Firmographics(employees=5000, country="DE"))
    assert outside.score == 0
    assert all(x.points == 0 for x in outside.reasons)


def test_every_reason_with_a_signal_carries_evidence():
    r = score_account(DEFS, found("HubSpot", "Intercom", "Salesforce", new=("HubSpot",)), ICP)
    for reason in r.reasons:
        if reason.kind != "firmographic":
            assert reason.evidence and reason.source


def test_nothing_found_scores_zero():
    r = score_account(DEFS, [], Icp(10, 100, 20, {}))
    assert r.score == 0 and r.reasons == []


def test_matching_is_case_insensitive():
    assert score_account(DEFS, found("hubspot"), Icp(10, 100, 20, {})).score == 40


def test_formula_text_is_readable():
    text = formula_text(DEFS, ICP)
    assert "30×[HubSpot]" in text and "15×[Intercom]" in text
    assert "10×[any of HubSpot, Salesforce]" in text
    assert "− 100×[any of Salesforce]" in text
    assert "20×[new signal]" in text

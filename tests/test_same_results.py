from scripts.same_results import differences


def test_tiny_float_noise_is_allowed_but_real_changes_are_not():
    a = {"auc": 0.88, "n": 30, "model": {"a": -0.24051859962078792}, "kinds": ["ghost"]}
    assert not list(differences(a, {**a, "model": {"a": -0.24051859962078800}}))
    assert list(differences(a, {**a, "auc": 0.87}))
    assert list(differences(a, {**a, "n": 29}))
    assert list(differences(a, {**a, "kinds": ["drift"]}))
    assert list(differences(a, {k: v for k, v in a.items() if k != "n"}))

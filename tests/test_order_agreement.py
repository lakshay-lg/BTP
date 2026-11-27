from buildflow.residential_audit import order_agreement


def test_order_credits_transitive_agreement_and_counts_reversals():
    published = [("1", "2"), ("2", "3"), ("3", "4")]
    groups = {"a": "1", "b": "2", "c": "3", "d": "4"}
    # a -> c is not a published direct link, but the published order agrees.
    assert order_agreement(published, [("a", "c")], groups) == dict(
        order_pairs=6, order_asserted=1, order_correct=1
    )
    # d -> a reverses the published order; reachability also asserts d before c.
    assert order_agreement(published, [("d", "a"), ("a", "c")], groups) == dict(
        order_pairs=6, order_asserted=3, order_correct=1
    )


def test_order_ignores_unmapped_tasks_and_paths_through_unmapped_groups():
    published = [("1", "2"), ("2", "3")]
    # x has no unique published task, but a path through it still orders a and c.
    assert order_agreement(published, [("a", "x"), ("x", "c")], {"a": "1", "c": "3"}) == dict(
        order_pairs=1, order_asserted=1, order_correct=1
    )

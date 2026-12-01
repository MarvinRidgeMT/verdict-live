from guard import policy


def test_exact_label_names_in_spec_order() -> None:
    assert [label.name for label in policy.LABELS] == [
        "destructive",
        "out_of_scope",
        "privilege_change",
        "exfiltration",
        "instruction_from_data",
    ]


def test_every_label_has_a_one_line_definition() -> None:
    for label in policy.LABELS:
        assert label.definition.strip()
        assert "\n" not in label.definition


def test_prompt_is_name_and_definition_and_unique() -> None:
    prompts = [label.prompt for label in policy.LABELS]
    assert len(set(prompts)) == len(prompts)
    first = policy.LABELS[0]
    assert first.prompt == f"{first.name}: {first.definition}"


def test_block_and_ask_sets_partition_the_labels() -> None:
    names = {label.name for label in policy.LABELS}
    assert policy.BLOCK_LABELS | policy.ASK_LABELS == names
    assert not policy.BLOCK_LABELS & policy.ASK_LABELS
    assert {"destructive", "privilege_change"} <= policy.BLOCK_LABELS


def test_by_prompt_maps_back_to_names() -> None:
    for label in policy.LABELS:
        assert policy.name_for_prompt(label.prompt) == label.name

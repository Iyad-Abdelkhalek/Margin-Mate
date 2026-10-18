"""Several EB Games accounts, each in its own Chrome profile on its own port."""
import ebgames_account as eb


def test_without_a_list_there_is_the_one_account_it_always_had():
    cfg = {"ebgames": {"background": True}}
    [(name, acc)] = eb.account_configs(cfg)
    assert acc is cfg
    assert eb._cdp_port(acc) == eb.DEFAULT_CDP_PORT
    assert eb._profile_dir(acc).endswith("chrome_ebgames")


def test_the_first_account_keeps_the_original_session():
    """Adding a second account must not sign the first one out."""
    cfg = {"ebgames": {"accounts": [{"name": "Main"}, {"name": "Second Acc"}]}}
    (n1, a1), (n2, a2) = eb.account_configs(cfg)
    assert (n1, n2) == ("Main", "Second Acc")
    assert eb._profile_dir(a1).endswith("chrome_ebgames")
    assert eb._cdp_port(a1) == eb.DEFAULT_CDP_PORT


def test_every_other_account_gets_its_own_profile_and_port():
    cfg = {"ebgames": {"accounts": [{"name": "Main"}, {"name": "Second Acc"}, {}]}}
    accs = [a for _, a in eb.account_configs(cfg)]
    assert len({eb._profile_dir(a) for a in accs}) == 3
    assert len({eb._cdp_port(a) for a in accs}) == 3
    assert eb._profile_dir(accs[1]).endswith("chrome_ebgames_second_acc")


def test_shared_options_reach_every_account_but_the_list_does_not():
    cfg = {"ebgames": {"background": True, "accounts": [{"name": "A"}, {"name": "B"}]}}
    for _, acc in eb.account_configs(cfg):
        assert acc["ebgames"]["background"] is True
        assert "accounts" not in acc["ebgames"]


def test_an_account_can_be_picked_by_name():
    cfg = {"ebgames": {"accounts": [{"name": "A"}, {"name": "B"}]}}
    assert eb._cdp_port(eb.account_config(cfg, "B")) == eb.DEFAULT_CDP_PORT + 1
    assert eb._cdp_port(eb.account_config(cfg)) == eb.DEFAULT_CDP_PORT
    try:
        eb.account_config(cfg, "C")
    except eb.EbGamesError:
        pass
    else:
        raise AssertionError("an unknown account must not fall back to another")

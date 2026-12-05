from forever_economy.daily import Action, allocate


def test_cash_time_listings_and_owned_materials_are_consumed_once():
    cash = ("cash", "First")
    lot = ("listing", "Test", "100", "1", "10")
    bag = ("bag", "First", "i:200")
    jobs = [
        Action("de", "First", "i:100", "disenchant", 1, 1, 40, {cash: 15, lot: 1}, {}),
        Action("vendor", "First", "i:100", "vendor", 5, 1, 20, {cash: 10, lot: 1}, {}),
        Action("craft", "First", "i:200", "craft", 1, 2, 10, {cash: 3, bag: 1}, {}),
        Action("mail", "First", "i:200", "mail", 1, 1, None, {cash: 1, bag: 1}, {}),
    ]
    r = allocate(jobs, {cash: 30, lot: 2, bag: 1}, 5)
    assert [(a["kind"], a["repetitions"]) for a in r["queue"]] == [
        ("de", 1),
        ("vendor", 1),
        ("craft", 1),
    ]
    assert r["minutes_used"] == 4 and r["capital_reserved"] == 28
    assert r["skips"] == {"insufficient bag": 1}


def test_flip_keeps_the_competitor_it_used_to_set_its_target():
    cheap = ("listing", "Test", "i:100", "1", "10")
    competing = ("listing", "Test", "i:100", "4", "100")
    vendor = Action("vendor", "First", "i:100", "vendor", 1, 1, 10, {competing: 1}, {})
    flip = Action("flip", "First", "i:100", "resell", 1, 1, 15, {cheap: 1}, {})
    limits = {cheap: 1, competing: 1}
    assert [r["kind"] for r in allocate([vendor, flip], limits, 3)["queue"]] == ["flip"]
    vendor.profit = 20
    assert [r["kind"] for r in allocate([vendor, flip], limits, 3)["queue"]] == ["vendor"]


def test_experiment_and_speculation_caps_jointly_limit_different_actors():
    spec = ("exposure", "speculative")
    experiments = ("exposure", "experiments")
    bank = ("cash", "Trader")
    mage = ("cash", "Artisan")
    jobs = [
        Action("flip", "Trader", "i:1", "resell", 1, 1, 30, {spec: 30, bank: 30}, {}),
        Action(
            "craft", "Artisan", "i:2", "craft", 1, 1, 20, {spec: 15, experiments: 15, mage: 15}, {}
        ),
        Action(
            "de",
            "Trader",
            "i:3",
            "destroy",
            1,
            1,
            10,
            {spec: 10, experiments: 10, bank: 6, mage: 4},
            {},
        ),
    ]
    for cap in ({spec: 50, experiments: 100}, {spec: 100, experiments: 20}):
        r = allocate(jobs, {bank: 100, mage: 100, **cap}, 10)
        assert [a["kind"] for a in r["queue"]] == ["flip", "craft"] and r["capital_reserved"] == 45

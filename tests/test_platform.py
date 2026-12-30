from oddsintel.accumulators import configured_target_period

def test_100x_target_is_weekly():
    assert configured_target_period(100.0) == 'weekly'

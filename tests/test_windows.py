import struct

import pytest

from archon_judge import panel, standard, windows

HOUR = 3_600_000


def test_masked_market_payouts_follow_column_order_and_the_first_close_after_payment():
    header = ['hyperliquid', '1h', ['A', 'B']]
    prices = struct.pack('<2q4d', 0, HOUR, 1, 2, 3, 4) + bytes(32)
    marked = prices + b'archon-panel-v5\0'
    mask = bytes([1, 0, 0, 1])
    a, b = b'["A", 1, 3.0]', b'["B", 0, 2]'
    complete = marked + mask + a + b
    times, summary, execution = panel._clock(complete, 0, header, 5)
    assert execution == (mask, {0: (1, 3.0), 1: (0, 2)})
    assert (times, summary) == ((0, HOUR), {
        'market_format': 'archon-panel-v5', 'payouts': 2, 'trading_mask': {'rows': 2, 'columns': 2, 'tradable': 2},
    })
    assert panel._clock(marked + mask, 0, header, None)[1]['payouts'] == 0
    for broken in (mask[:-1], bytes([2]) + mask[1:], mask + a[:-1], mask + a + a, mask + b + a,
                   mask + b'["A",1,3.0]', mask + b'["A", 1, 2]', mask + b'["B", 1, 4]',
                   mask + b'["C", 0, 2]', mask + b'["A", true, 3]', mask + b'["A", 3600001, 3]'):
        with pytest.raises(ValueError):
            panel._clock(marked + broken, 0, header, None)
    for data, version in ((prices, 5), (complete, 2)):
        with pytest.raises(ValueError, match='original replay'):
            panel._clock(data, 0, header, version)


def test_a_window_opens_at_the_next_close_and_runs_forward_days():
    start, end = windows.opening(10 * HOUR + 1, 4 * HOUR)
    assert start == 12 * HOUR
    assert end - start == windows.FORWARD_DAYS * windows.DAY_MS
    assert windows.opening(12 * HOUR, 4 * HOUR)[0] == 16 * HOUR  # strictly after: a close that has happened is not next


def close(ret, dd, **hosted):
    return {'paper': {'return_pct': ret, 'drawdown_pct': dd}, **hosted}


VERDICT = {'levels': {str(standard.STRESS_FEE_BPS): {'drawdown_pct': -30.0}}}


def test_a_window_without_a_line_withdraws_past_the_tested_fall_and_on_no_hosted_return():
    assert not windows.withdraws(close(4.0, -12.0, testnet_return_pct=-60.0, parity_return_pct=-60.0), VERDICT)
    assert windows.withdraws(close(4.0, -30.5), VERDICT)
    assert not windows.withdraws(close(-9.0, -29.0), VERDICT)  # a loss alone withdraws nothing
    assert not windows.withdraws(close(4.0, -60.0), None)  # no verdict, no fall to compare with


def test_a_window_with_a_line_withdraws_only_past_half_again_the_tested_fall():
    verdict = {'levels': {str(standard.STRESS_FEE_BPS): {'drawdown_pct': -14.0}}}
    assert windows.line(-14.0) == -21.0
    assert not windows.withdraws(close(4.0, -20.9, line_pct=-21.0), verdict)
    assert windows.withdraws(close(4.0, -21.1, line_pct=-21.0), verdict)
    assert not windows.withdraws(close(4.0, -60.0, line_pct=None), None)
    assert windows.line(-25.0) == -30.0  # never deeper than 30%
    assert windows.line(-41.0) == -41.0  # unless the test itself fell further
